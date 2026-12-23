"""The functions for tools that judge manifests: the formats of the conformance cases."""

import json
import re
from copy import deepcopy
from decimal import Decimal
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
    note: JsonObject = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "additionalProperties": False,
    }
    given: JsonObject = {
        "language": "cel",
        "expression": "${ x.text }",
        "form": "member",
        "variables": {"x": variable(note, {})},
    }
    assert checking.evaluate(given) == {"outcome": "absent", "type": {"type": "string"}}


EXPRESSION = 'the given of an expression case is not of the case format at "'


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ([], f'{EXPRESSION}": Value has the wrong type: [] is not of type "object"'),
        ({"language": "jsonata", "expression": "1"}, "'jsonata' is not known"),
        (
            {"language": "cel", "expression": "1", "form": "template"},
            f'{EXPRESSION}/form": Value is not one of the allowed values: "template" is not one of'
            ' ["expression", "manifest-string", "member"]',
        ),
        (
            {"language": "cel", "expression": 1},
            f'{EXPRESSION}/expression": Value has the wrong type: 1 is not of type "string"',
        ),
        ({"language": "cel", "expression": ""}, f'{EXPRESSION}/expression": String is too'),
        (
            {"language": "cel", "expression": "", "form": "member"},
            f'{EXPRESSION}/expression": String is too',
        ),
        ({"language": "cel", "expression": "1", "variables": []}, f'{EXPRESSION}/variables": '),
        (
            {"language": "cel", "expression": "x", "variables": {"x": 1}},
            f'{EXPRESSION}/variables/x"',
        ),
        (
            {"language": "cel", "expression": "x", "variables": {"x": {"value": 1}}},
            f'{EXPRESSION}/variables/x": Required property is missing: the required members'
            ' ["type"] are missing',
        ),
        (
            {"language": "cel", "expression": "x", "variables": {"x": {"type": {}}}},
            f'{EXPRESSION}/variables/x": Required property is missing: the required members'
            ' ["value"] are missing',
        ),
        (
            {"language": "cel", "expression": "x", "variables": {"x": variable(5, 1)}},
            f'{EXPRESSION}/variables/x/type": Value has the wrong type: 5 is not of type "object"',
        ),
        (
            {"language": "cel", "expression": "x", "variables": {"x": variable(True, 1)}},
            f'{EXPRESSION}/variables/x/type": Value has the wrong type',
        ),
        (
            {
                "language": "cel",
                "expression": "x",
                "variables": {"x": {"type": {}, "value": 1, "valueOutsideTyp": True}},
            },
            f'{EXPRESSION}/variables/x/valueOutsideTyp": Object has a property that is not allowed',
        ),
        (
            {"language": "cel", "expression": "1", "langauge": "cel"},
            f'{EXPRESSION}/langauge": Object has a property that is not allowed: "langauge"',
        ),
    ],
)
def test_an_expression_case_that_its_format_rejects(given: JsonValue, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        checking.evaluate(given)


DATED: JsonObject = {"type": "string", "format": "date-time"}
CLOSED: JsonObject = {
    "type": "object",
    "properties": {"a": {"type": "string"}},
    "additionalProperties": False,
}


@pytest.mark.parametrize(
    ("schema", "value", "outside", "message"),
    [
        (
            {"type": "integer"},
            1,
            True,
            "the value of the variable x is a value of its type, but valueOutsideType says that",
        ),
        (
            {"type": "integer"},
            "a",
            False,
            "the value of the variable x is not a value of its type, and valueOutsideType does",
        ),
        ({"type": "integer"}, "a", None, "the value of the variable x is not a value of its"),
        (DATED, "2026-02-30T10:00:00Z", None, "the value of the variable x is not a value of"),
        (DATED, "2026-02-28T10:00:00Z", True, "the value of the variable x is a value of its"),
        (CLOSED, {"a": 1}, False, "the value of the variable x is not a value of its type"),
        (
            {"type": "object", "properties": {"a": {"type": "string"}}},
            {"a": "b"},
            None,
            'the type of the variable x is not a schema of the type profile at "": ',
        ),
        (
            {"type": "string", "pattern": "("},
            "(",
            True,
            "the type of the variable x is not a schema of the type profile",
        ),
        (
            {"type": "object", "$defs": {}, "$ref": "#/$defs/none"},
            {},
            None,
            "the type of the variable x is not a schema of the type profile",
        ),
        ({"type": "nonsense"}, 1, None, "the type of the variable x is not a schema of the"),
    ],
)
def test_a_variable_the_case_format_forbids_is_refused(
    schema: JsonValue, value: JsonValue, outside: bool | None, message: str
) -> None:
    declared: JsonObject = {"type": schema, "value": value}
    if outside is not None:
        declared["valueOutsideType"] = outside
    given: JsonObject = {"language": "cel", "expression": "x", "variables": {"x": declared}}
    with pytest.raises(ValueError, match=re.escape(message)):
        checking.evaluate(given)


@pytest.mark.parametrize(
    ("schema", "value", "outside", "outcome"),
    [
        ({"type": "integer"}, 1, None, "value"),
        ({"type": "integer"}, 1, False, "value"),
        ({"type": "integer"}, "a", True, "evaluation-error"),
        (DATED, "2026-02-28T10:00:00Z", None, "value"),
        (DATED, "2026-02-30T10:00:00Z", True, "evaluation-error"),
        (CLOSED, {"a": "b"}, None, "value"),
        (CLOSED, {"a": 1}, True, "evaluation-error"),
        ({}, 1, None, "type-error"),
    ],
)
def test_a_variable_in_or_outside_its_type_as_it_says_is_evaluated(
    schema: JsonValue, value: JsonValue, outside: bool | None, outcome: str
) -> None:
    declared: JsonObject = {"type": schema, "value": value}
    if outside is not None:
        declared["valueOutsideType"] = outside
    given: JsonObject = {"language": "cel", "expression": "x", "variables": {"x": declared}}
    assert checking.evaluate(given)["outcome"] == outcome


def test_a_variable_that_lies_outside_its_type_on_purpose_is_evaluated() -> None:
    given: JsonObject = {
        "language": "cel",
        "expression": "x",
        "variables": {"x": {"type": {"type": "integer"}, "value": "a", "valueOutsideType": True}},
    }
    assert checking.evaluate(given)["outcome"] == "evaluation-error"


VALIDATION = 'the given of a validation case is not of the case format at "'
ONE: JsonObject = {"a.yaml": {}}
"""A map of one manifest, which the case format accepts whatever the manifest is."""


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ([], f'{VALIDATION}": Value has the wrong type: [] is not of type "object"'),
        ({}, f'{VALIDATION}": Required property is missing: the required members ["manifests"]'),
        ({"manifests": []}, f'{VALIDATION}/manifests": Value has the wrong type'),
        (
            {"manifests": ONE, "environment": {}},
            f'{VALIDATION}/environment": Required property is missing: the required members'
            ' ["name"] are missing',
        ),
        (
            {"manifests": ONE, "enviroment": {"name": "dev"}},
            f'{VALIDATION}/enviroment": Object has a property that is not allowed: "enviroment"',
        ),
        (
            {"manifests": ONE, "environment": {"name": "dev", "secrets": "not-a-list"}},
            f'{VALIDATION}/environment/secrets": Value has the wrong type: "not-a-list" is not of'
            ' type "array"',
        ),
        (
            {"manifests": ONE, "registry": {}},
            f'{VALIDATION}/registry": Required property is missing: the required members'
            ' ["versions"] are missing',
        ),
        (
            {"manifests": ONE, "registry": {"versions": [], "transition": {}}},
            f'{VALIDATION}/registry/transition": Required property is missing: the required'
            ' members ["kind", "name", "version", "to"] are missing',
        ),
        (
            {"manifests": ONE, "files": {"../../etc/passwd": "x"}},
            f'{VALIDATION}/files": Property name is not allowed',
        ),
        ({"manifests": {"A.yaml": {}}}, f'{VALIDATION}/manifests": Property name is not allowed'),
        ({"manifests": ONE, "now": "not a time"}, f'{VALIDATION}/now": String does not match'),
        ({"manifests": ONE, "files": {"a": 1}}, f'{VALIDATION}/files/a": '),
        ({"manifests": {}}, f'{VALIDATION}/manifests": it gives no manifest'),
        ({"manifests": {}, "files": {"a.yaml": "a: 1\n"}}, f'{VALIDATION}/manifests": it gives'),
        (
            {"manifests": ONE, "now": "2026-02-30T10:00:00Z"},
            f"{VALIDATION}/now\": '2026-02-30T10:00:00Z' is no instant",
        ),
        ({"manifests": ONE, "now": "2026-03-01T24:00:00Z"}, f'{VALIDATION}/now": '),
        ({"manifests": ONE, "now": "2026-03-01T10:00:00+24:00"}, f'{VALIDATION}/now": '),
    ],
)
def test_a_validation_case_that_its_format_rejects(given: JsonValue, message: str) -> None:
    for function in (checking.validate, checking.scopes):
        with pytest.raises(ValueError, match=re.escape(message)):
            function(given)


def test_a_registry_and_an_environment_in_the_case_format_are_taken() -> None:
    given: JsonObject = {
        "manifests": {"count.yaml": process("${ input.n }")},
        "environment": {"name": "dev", "secrets": ["dev/a"], "principals": ["user:a"]},
        "registry": {
            "versions": [],
            "transition": {"kind": "Process", "name": "count", "version": "1.0.0", "to": "draft"},
        },
        "now": "2026-03-01T10:00:00Z",
    }
    # Every context is taken: the transition of the registry is checked, and found not allowed.
    assert found(given) == ("invalid", [("PGV061", "count.yaml", "/metadata/version")])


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


def listing(result: JsonObject) -> tuple[JsonValue, list[tuple[JsonValue, ...]]]:
    return result["outcome"], [
        (each["code"], each["source"], each["pointer"]) for each in diagnostics(result)
    ]


def found(given: JsonObject) -> tuple[JsonValue, list[tuple[JsonValue, ...]]]:
    return listing(checking.validate(given))


def found_files(files: dict[str, JsonValue]) -> tuple[JsonValue, list[tuple[JsonValue, ...]]]:
    return listing(checking.validate_files(files))


def test_a_descriptor_given_as_a_file_is_validated_as_embedded() -> None:
    files = label_desk()
    expected = ("invalid", [("PGV069", "processgrid.yaml", "/spec/exports/processes/0")])
    assert found(embedded(files)) == expected
    assert found_files(files) == expected


def test_the_package_of_the_guide_is_valid_with_its_descriptor_as_a_file() -> None:
    files = label_desk()
    files["processgrid.yaml"] = (LABEL_DESK / "processgrid.yaml").read_text(encoding="utf-8")
    assert found_files(files) == ("valid", [])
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
    assert found_files(files) == expected
    assert found(embedded(files)) == expected


def test_a_listed_path_that_exists_is_valid_as_a_file_and_embedded() -> None:
    files: dict[str, JsonValue] = {"processgrid.yaml": LISTING.format("docs"), "docs/a.md": "a"}
    assert found_files(files) == ("valid", [])
    assert found(embedded(files)) == ("valid", [])


@pytest.mark.parametrize("top", ["", "sub/"])
def test_a_descriptor_file_that_its_schema_rejects_is_reported(top: str) -> None:
    files: dict[str, JsonValue] = {f"{top}processgrid.yaml": "kind: Package\n"}
    outcome, listed = found_files(files)
    assert (outcome, [code for code, _, _ in listed]) == ("invalid", ["PGS001"])
    assert found(embedded(files, f"{top}processgrid.yaml")) == (outcome, listed)


def test_a_descriptor_file_that_cannot_be_read_is_reported() -> None:
    outcome, listed = found_files({"processgrid.yaml": "a: [not yaml"})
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


def test_a_number_of_too_many_digits_to_write_is_reported_as_not_canonical() -> None:
    files = label_desk()
    files["processgrid.yaml"] = (LABEL_DESK / "processgrid.yaml").read_text(encoding="utf-8")
    skill = str(files["skills/match-label.yaml"])
    files["skills/match-label.yaml"] = skill.replace("maximum: 1", "maximum: 1" + "0" * 5000)
    outcome, listed = found_files(files)
    assert outcome == "invalid"
    assert ("PGV058", "skills/match-label.yaml", "/spec/output/properties/score/maximum") in listed
    [diagnostic] = [d for d in diagnostics(checking.validate_files(files)) if d["code"] == "PGV058"]
    assert diagnostic["message"] == (
        "The number 1.0000000000000000\u2026e+5000 cannot be written exactly in canonical JSON."
    )


def test_a_number_of_too_many_digits_in_a_wrong_place_is_shown_cut_short() -> None:
    given: JsonObject = {"manifests": {"count.yaml": process(1)}}
    manifest = given["manifests"]
    assert isinstance(manifest, dict)
    assert isinstance(manifest["count.yaml"], dict)
    manifest["count.yaml"]["metadata"] = {"name": 10**5000, "version": "1.0.0"}
    [diagnostic] = diagnostics(checking.validate(given))
    assert (diagnostic["code"], diagnostic["pointer"]) == ("PGS002", "/metadata/name")
    assert str(diagnostic["message"]).endswith("0" * 98 + '\u2026 is not of type "string"')


@pytest.mark.parametrize(
    ("path", "old", "new", "codes"),
    [
        ("skills/match-label.yaml", "maximum: 1", "maximum: 1" + "0" * 5000, {"PGV022", "PGV058"}),
        ("skills/match-label.yaml", "maximum: 1", "maximum: 1e999999", {"PGV022", "PGV058"}),
        ("skills/match-label.yaml", "version: 1.0.0", 'version: "\\ud800"', {"PGV001", "PGV015"}),
        ("skills/match-label.yaml", "kind: Skill", "a: &x {b: *x}\nkind: Skill", {"PGV003"}),
        ("processgrid.yaml", "    - evals", "    - evals\n    - ../../../etc", {"PGS014"}),
        ("processgrid.yaml", "    - evals", "    - evals\n    - /etc", {"PGS014"}),
    ],
)
def test_a_file_wrong_in_any_way_has_a_result(
    path: str, old: str, new: str, codes: set[str]
) -> None:
    files = label_desk()
    files["processgrid.yaml"] = (LABEL_DESK / "processgrid.yaml").read_text(encoding="utf-8")
    assert old in str(files[path])
    files[path] = str(files[path]).replace(old, new, 1)
    for outcome, listed in (found_files(files), found(embedded(files))):
        assert (outcome, {str(code) for code, _, _ in listed} >= codes) == ("invalid", True)


FILES = "the files of a package and the given beside them is not of the case format at "


@pytest.mark.parametrize(
    ("files", "given", "message"),
    [
        ({}, None, "the files of the package hold no file of manifests: nothing to check"),
        ({"readme.md": "a"}, None, "the files of the package hold no file of manifests"),
        ({".hidden/a.yaml": "a: 1\n"}, None, f'{FILES}"/files": Property name is not allowed'),
        ({"skills/a.yaml": "a: 1\n"}, {"manifests": {}}, "the given beside the files has manif"),
        ({"skills/a.yaml": "a: 1\n"}, {"files": {}}, "the given beside the files has files"),
        ({"skills/a.yaml": "a: 1\n"}, [], "the given beside the files is not an object"),
        ([], None, f'{FILES}"/files": Value has the wrong type'),
        ({"a.yaml": 1}, None, f'{FILES}"/files/a.yaml": '),
        ({"a.yaml": "a: 1\n"}, {"now": "2026-02-29T10:00:00Z"}, f'{FILES}"/now": \'2026-02-29'),
        ({"a.yaml": "a: 1\n"}, {"enviroment": {"name": "dev"}}, f'{FILES}"/enviroment": Object'),
        ({"a.yaml": "a: 1\n"}, {"environment": {}}, f'{FILES}"/environment": Required property'),
    ],
)
def test_a_package_of_files_that_the_case_format_rejects_is_refused(
    files: JsonValue, given: JsonValue, message: str
) -> None:
    for function in (checking.validate_files, checking.scopes_files):
        with pytest.raises(ValueError, match=re.escape(message)):
            function(files, given=given)


def test_a_package_of_files_is_validated_with_the_contexts_beside_it() -> None:
    files: dict[str, JsonValue] = {"count.yaml": json.dumps(process("${ input.n }"))}
    assert checking.validate_files(files) == {"outcome": "valid", "diagnostics": []}
    beside: JsonObject = {
        "registry": {
            "versions": [],
            "transition": {"kind": "Process", "name": "count", "version": "1.0.0", "to": "draft"},
        },
        "now": "2024-02-29T10:00:00Z",
    }
    found = checking.validate_files(files, given=beside)
    assert listing(found) == ("invalid", [("PGV061", "count.yaml", "/metadata/version")])
    assert checking.validate({"manifests": {"count.yaml": process("${ input.n }")}, **beside}) == (
        found
    )


def test_the_scopes_of_a_package_of_files_are_those_of_its_manifests() -> None:
    files: dict[str, JsonValue] = {
        "count.yaml": json.dumps(process("${ input.n }")),
        "processgrid.yaml": LISTING.format("count.yaml"),
    }
    [place] = checking.scopes_files(files)
    assert (place["manifest"], place["pointer"]) == ("count.yaml", "/spec/steps/done/output")
    variables = place["variables"]
    assert isinstance(variables, dict)
    assert variables["input"] == INPUT
    # A descriptor that leaves the file out of its manifests leaves no place to check.
    files["processgrid.yaml"] = LISTING.format("docs")
    assert checking.scopes_files(files) == []


def test_admits_tells_whether_a_value_is_a_value_of_a_type() -> None:
    """The engine's validation of values: exact numbers, portable patterns, pointers."""
    bound: JsonObject = {"type": "number", "minimum": Decimal("1.0000000000000001")}
    assert checking.admits(bound, Decimal("1.0000000000000001")) == {
        "valid": True,
        "diagnostics": [],
    }
    below = checking.admits(bound, 1)
    assert below["valid"] is False
    assert below["diagnostics"]
    shaped: JsonObject = {
        "type": "object",
        "properties": {"code": {"type": "string", "pattern": "^[A-Z]{3}$"}},
    }
    assert checking.admits(shaped, {"code": "ABC"})["valid"] is True
    wrong = checking.admits(shaped, {"code": "abc"})
    assert wrong["valid"] is False
    assert [d["pointer"] for d in diagnostics(wrong)] == ["/code"]
    assert checking.admits(True, "anything") == {"valid": True, "diagnostics": []}
    assert checking.admits(False, 1)["valid"] is False


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        ("string", "an object or a boolean"),
        (None, "an object or a boolean"),
        ({"$ref": "#/$defs/missing"}, "cannot decide"),
    ],
)
def test_admits_refuses_a_schema_that_is_not_one(schema: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        checking.admits(schema, 1)  # type: ignore[arg-type]


def test_admits_cannot_decide_a_pattern_beyond_what_the_engine_compiles() -> None:
    """The pattern is portable; matching it is beyond the engine, never a silent answer."""
    schema: JsonObject = {"type": "string", "pattern": "(?:ab){100001}"}
    assert checking.admits(schema, 1)["valid"] is False  # not a string: no match is needed
    with pytest.raises(ValueError, match="cannot decide"):
        checking.admits(schema, "ab")
