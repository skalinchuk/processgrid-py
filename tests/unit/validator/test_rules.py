"""The rules of reading and schema validity, and of identity and reference resolution."""

from collections.abc import Mapping
from decimal import Decimal

import pytest
from tests.unit.validator.manifests import environment, package, process, skill

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, Fix, Span
from processgrid.core.documents import Parsed
from processgrid.core.validator import Document, Link, World, validate
from processgrid.core.validator.context import Accepted, Context
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.rules import identity, reading
from processgrid.core.validator.versions import Version

SCHEMAS = _spec.schema_set()


def check(
    manifests: Mapping[str, JsonValue], files: Mapping[str, bytes | Link] | None = None
) -> list[Diagnostic]:
    documents = [Document(name, Parsed(value)) for name, value in manifests.items()]
    documents += [
        Document(name, content)
        for name, content in (files or {}).items()
        if name.endswith(".yaml") and isinstance(content, bytes)
    ]
    return validate(World(tuple(documents), files), SCHEMAS)


def where(found: list[Diagnostic]) -> list[tuple[str, str | None, str]]:
    return [(d.code, d.source, d.pointer) for d in found]


def one(found: list[Diagnostic]) -> Diagnostic:
    assert len(found) == 1, where(found)
    return found[0]


# --- reading and schema validity -------------------------------------------------------------


def test_the_diagnostics_of_reading_are_reported_by_their_rules() -> None:
    files: dict[str, bytes | Link] = {
        "one.yaml": b"a: 1\n---\nb: 2\n",
        "two.yaml": b"a: 1\na: 2\n",
        "three.yaml": b"a: .nan\n",
    }
    found = check({"bench.yaml": environment()}, files)
    assert where(found) == [
        ("PGV001", "one.yaml", ""),
        ("PGV003", "three.yaml", "/a"),
        ("PGV002", "two.yaml", ""),
    ]
    assert all(d.severity == "error" for d in found)


def typed(schema: JsonValue) -> JsonObject:
    return skill(
        input_type={"type": "object", "properties": {"a": schema}, "additionalProperties": False}
    )


def test_the_violations_of_the_type_profile_are_reported_by_their_rules() -> None:
    schemas: dict[str, JsonValue] = {
        "PGV004": {"type": "string", "pattern": "(a"},
        "PGV005": {"anyOf": [{"type": "string"}, {"type": "string"}]},
        "PGV006": {"$ref": "#/$defs/none"},
        "PGV008": {
            "type": "object",
            "properties": {},
            "required": ["x"],
            "additionalProperties": False,
        },
        "PGV009": {"type": "string", "enum": ["a", None]},
        "PGV010": {"type": "string", "minLength": 3, "maxLength": 2},
        "PGV011": {"type": "array", "items": False},
    }
    for code, schema in schemas.items():
        assert [d.code for d in check({"a.yaml": typed(schema)})] == [code]
    looping = skill(
        input_type={
            "$defs": {"Loop": {"$ref": "#/$defs/Loop"}},
            "type": "object",
            "properties": {"a": {"$ref": "#/$defs/Loop"}},
            "additionalProperties": False,
        }
    )
    assert where(check({"a.yaml": looping})) == [
        ("PGV007", "a.yaml", "/spec/input/$defs/Loop/$ref")
    ]


READING: JsonValue = {"$defs": {"Reading": {"type": "number"}}, "type": "number"}


def with_reference(reference: str, at: str = "skills") -> dict[str, JsonValue]:
    return {f"{at}/a.yaml": typed({"$ref": reference})}


def file_problem(reference: str, files: Mapping[str, bytes | Link]) -> list[str]:
    return [d.message for d in check(with_reference(reference), files) if d.code == "PGV006"]


def test_a_reference_to_a_schema_file_is_resolved_with_the_files() -> None:
    good = {"skills/types/r.schema.json": b'{"$defs": {"R": {"type": "number"}}, "type": "number"}'}
    assert file_problem("types/r.schema.json", good) == []
    assert file_problem("types/r.schema.json#/$defs/R", good) == []
    inside = skill(
        input_type={
            "$defs": {"D": {"type": "number"}},
            "type": "object",
            "properties": {"a": {"$ref": "#/$defs/D"}},
            "additionalProperties": False,
        }
    )
    assert check({"a.yaml": inside}, {}) == []
    # Without the files, a reference to a file is not checked.
    assert check(with_reference("types/missing.schema.json")) == []


NOT_PROFILE = "is not a schema of the type profile"


def test_every_reason_a_reference_to_a_schema_file_does_not_resolve() -> None:
    files: dict[str, bytes | Link] = {
        "skills/types/r.schema.json": b'{"$defs": {"R": {"type": "number"}}, "type": "number"}',
        "skills/types/text.schema.json": b"type: number\n",
        "skills/types/open.schema.json": b'{"type": "object"}',
        "skills/types/bounds.schema.json": b'{"type": "string", "minLength": 3, "maxLength": 2}',
        "skills/types/b.yaml": b"a: [",
        "skills/types/d.schema.json/x": b"{}",
    }
    cases = {
        "../../x.schema.json": "the path '../../x.schema.json' leads outside the package",
        "types/none.schema.json": "the file 'types/none.schema.json' does not exist",
        "types/d.schema.json": "the file 'types/d.schema.json' does not exist (it is a directory)",
        "types/text.schema.json": "the file 'types/text.schema.json' is not a JSON document",
        "types/open.schema.json": f"the file 'types/open.schema.json' {NOT_PROFILE}",
        "types/bounds.schema.json": f"the file 'types/bounds.schema.json' {NOT_PROFILE}",
        "types/r.schema.json#/$defs/S": "the file 'types/r.schema.json' has no schema at"
        " '#/$defs/S'",
    }
    for reference, problem in cases.items():
        assert file_problem(reference, files) == [
            f"The reference '{reference}' does not resolve: {problem}."
        ], reference
    manifests = {**with_reference("m.schema.json"), "skills/m.schema.json": environment()}
    assert [d.message for d in check(manifests, {})] == [
        "The reference 'm.schema.json' does not resolve: the file 'm.schema.json' is a manifest,"
        " not a JSON document."
    ]
    found = one(
        [d for d in check(with_reference("types/none.schema.json"), files) if d.code == "PGV006"]
    )
    assert found.pointer == "/spec/input/properties/a/$ref"
    assert found.source == "skills/a.yaml"
    assert found.fix == Fix("Name a schema file of the package that exists, and its definition.")


def test_the_references_to_files_are_found_wherever_a_type_holds_a_schema() -> None:
    missing: JsonObject = {"$ref": "m.schema.json"}
    schema: JsonValue = {
        "$defs": {"D": missing},
        "type": "object",
        "properties": {
            "a": {"anyOf": [{"type": "null"}, missing]},
            "b": {"type": "array", "prefixItems": [missing], "items": missing},
            "c": {"type": "object", "additionalProperties": missing},
        },
        "additionalProperties": False,
    }
    manifest = skill(input_type=schema)
    found = [d.pointer for d in check({"a.yaml": manifest}, {}) if d.code == "PGV006"]
    assert found == [
        "/spec/input/$defs/D/$ref",
        "/spec/input/properties/a/anyOf/1/$ref",
        "/spec/input/properties/b/items/$ref",
        "/spec/input/properties/b/prefixItems/0/$ref",
        "/spec/input/properties/c/additionalProperties/$ref",
    ]


def test_the_references_of_a_schema_skip_what_is_no_schema() -> None:
    odd: JsonValue = {"properties": 1, "anyOf": 1, "items": 1, "$ref": 2, "const": {"$ref": "x"}}
    assert list(reading._references(odd, "")) == []  # pyright: ignore[reportPrivateUsage]
    assert list(reading._references([], "")) == []  # pyright: ignore[reportPrivateUsage]
    names: JsonValue = {"propertyNames": {"$ref": "n.schema.json"}, "oneOf": [{"$ref": "#/x"}]}
    assert list(reading._references(names, "/t")) == [  # pyright: ignore[reportPrivateUsage]
        ("/t/propertyNames/$ref", "n.schema.json"),
        ("/t/oneOf/0/$ref", "#/x"),
    ]


# --- identity --------------------------------------------------------------------------------


def test_two_manifests_of_one_identity_are_both_reported() -> None:
    found = check({"a.yaml": skill(), "b.yaml": skill(), "c.yaml": skill(version="1.1.0")})
    assert where(found) == [("PGV012", "a.yaml", "/metadata"), ("PGV012", "b.yaml", "/metadata")]
    assert [d.message for d in found] == [
        "Another Skill named 'measure-ph' of version 1.0.0 is in b.yaml.",
        "Another Skill named 'measure-ph' of version 1.0.0 is in a.yaml.",
    ]
    assert found[0].fix == Fix("Rename one of them, or give it another version.")
    environments = check(
        {"a.yaml": environment(), "b.yaml": environment(), "c.yaml": environment()}
    )
    assert [d.message for d in environments] == [
        "Another Environment named 'bench' is in b.yaml.",
        "Another Environment named 'bench' is in a.yaml.",
        "Another Environment named 'bench' is in a.yaml.",
    ]
    assert check({"a.yaml": environment(), "b.yaml": skill(name="bench")}) == []


def test_versions_that_differ_only_in_build_metadata_are_one_identity() -> None:
    found = check({"a.yaml": skill(version="1.0.0+a"), "b.yaml": skill(version="1.0.0+b")})
    assert where(found) == [("PGV012", "a.yaml", "/metadata"), ("PGV012", "b.yaml", "/metadata")]
    assert [d.message for d in found] == [
        "Another Skill named 'measure-ph' of version 1.0.0+b is in b.yaml.",
        "Another Skill named 'measure-ph' of version 1.0.0+a is in a.yaml.",
    ]
    # A pre-release is another version.
    assert check({"a.yaml": skill(version="1.0.0-a"), "b.yaml": skill(version="1.0.0")}) == []


def test_identity_is_checked_within_one_package() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package("lab"),
        "lab/a.yaml": environment(),
        "units/processgrid.yaml": package("units"),
        "units/a.yaml": environment(),
    }
    assert check(manifests) == []
    manifests["lab/b.yaml"] = environment()
    assert where(check(manifests)) == [
        ("PGV012", "lab/a.yaml", "/metadata"),
        ("PGV012", "lab/b.yaml", "/metadata"),
    ]


def test_a_name_too_long_and_a_range_that_admits_nothing() -> None:
    name = "a" + "-b" * 32
    found = check({"p.yaml": process(f"{name}@>=2.0.0 <1.0.0")})
    assert where(found) == [
        ("PGV013", "p.yaml", "/spec/steps/measure/uses"),
        ("PGV014", "p.yaml", "/spec/steps/measure/uses"),
        ("PGV015", "p.yaml", "/spec/steps/measure/uses"),
    ]
    too_long, empty, _ = found
    assert too_long.message == f"The name '{name}' is longer than 63 characters."
    assert too_long.fix == Fix("Use a name of at most 63 characters.")
    assert too_long.span == Span(0, 65)
    assert empty.message == "The range '>=2.0.0 <1.0.0' admits no version."
    assert empty.fix == Fix("Write a range whose lower bound is below its upper bound.")
    assert empty.span == Span(66, 80)
    assert where(check({"p.yaml": process("a" + "-b" * 30 + "c@^1")}))[0][0] == "PGV015"


def manifest(value: JsonObject, kind: str, name: str) -> Manifest:
    return Manifest("p.yaml", value, kind, name, Version(1, 0, 0), None)


def test_a_range_outside_the_grammar_is_left_to_the_schema() -> None:
    value = process("measure-ph@bad")
    context = Context(World(()), SCHEMAS, Accepted([manifest(value, "Process", "check")]))
    assert list(identity.range_admits_nothing(context)) == []


def test_an_unresolved_reference_says_what_is_available() -> None:
    found = one(check({"p.yaml": process(), "s.yaml": skill(version="2.0.0")}))
    assert (found.code, found.source, found.pointer) == (
        "PGV015",
        "p.yaml",
        "/spec/steps/measure/uses",
    )
    assert found.message == (
        "No Skill, Agent or Process named 'measure-ph' in the range '^1' is available;"
        " the versions are 2.0.0."
    )
    assert found.fix == Fix("Refer to an available Skill, Agent or Process: check, measure-ph.")
    agent = one(check({"p.yaml": process("reader@^1", kind="agent")}))
    assert agent.message == "No Agent named 'reader' in the range '^1' is available."
    assert agent.fix == Fix("Refer to an available Agent: none is available.")
    trigger: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Trigger",
        "metadata": {"name": "t"},
        "spec": {
            "type": "api",
            "target": {"process": "intake", "channel": "stable"},
            "mode": "async",
        },
    }
    named = one(check({"t.yaml": trigger}))
    assert (named.code, named.pointer) == ("PGV015", "/spec/target/process")
    assert named.message == "No Process named 'intake' is available."


def test_a_reference_to_a_manifest_of_another_kind_only() -> None:
    found = one(check({"p.yaml": process(kind="subprocess"), "s.yaml": skill()}))
    assert (found.code, found.pointer) == ("PGV016", "/spec/steps/measure/uses")
    assert found.message == "'measure-ph' is a Skill, but a Process is required here."
    assert found.fix == Fix("Use a step or member that takes a Skill, or refer to a Process.")
    agent: JsonObject = {**skill(), "kind": "Agent"}
    del agent["spec"]
    agent["spec"] = {
        "description": "Reads.",
        "model": {"connection": "reader"},
        "instructions": "Read.",
        "output": {"type": "number"},
        "policy": {"maxTurns": 1},
    }
    both = one(check({"p.yaml": process(kind="subprocess"), "s.yaml": skill(), "a.yaml": agent}))
    assert both.message == "'measure-ph' is a Agent and a Skill, but a Process is required here."
    ambiguous = one(check({"p.yaml": process(), "s.yaml": skill(), "a.yaml": agent}))
    assert (ambiguous.code, ambiguous.pointer) == ("PGV017", "/spec/steps/measure/uses")
    assert ambiguous.message == (
        "The reference 'measure-ph@^1' is ambiguous: Skill 'measure-ph' 1.0.0 in s.yaml;"
        " Agent 'measure-ph' 1.0.0 in a.yaml."
    )
    assert ambiguous.fix == Fix(
        "Rename one of the manifests, or depend on only one of the packages."
    )


def test_a_reference_to_a_rejected_manifest_is_not_reported() -> None:
    rejected = {**skill(), "spec": {}}
    assert [d.code[:3] for d in check({"p.yaml": process(), "s.yaml": rejected})] == ["PGS"]


@pytest.mark.parametrize(
    ("version", "codes"),
    [
        ("1.1.0", ["PGS"]),
        ("1.0.1-rc.1", ["PGS", "PGV021"]),
        ("2.0.0", ["PGS", "PGV021"]),
        ("1.0.0", ["PGS", "PGV021"]),
        ("0.9.0", ["PGS", "PGV021"]),
        ("not-a-version", ["PGS", "PGS", "PGV021"]),
    ],
)
def test_a_reference_that_may_name_a_rejected_higher_version_is_not_checked(
    version: str, codes: list[str]
) -> None:
    # The accepted 1.0.0 needs a vial the step does not give; the rejected version would be named
    # instead of it only when the range admits it and it is the higher.
    rejected = {**skill(version=version), "spec": {}}
    found = check({"p.yaml": process(), "old.yaml": skill(), "new.yaml": rejected})
    assert [d.code[:3] if d.code.startswith("PGS") else d.code for d in found] == codes


@pytest.mark.parametrize(
    ("version", "reported"), [("1.0.0", True), ("2.0.0", False), ("not-a-version", False)]
)
def test_a_rejected_manifest_hides_a_missing_one_only_when_the_range_admits_it(
    version: str, reported: bool
) -> None:
    rejected = {**skill("paint", version), "spec": {}}
    found = check({"p.yaml": process("paint@^2"), "paint.yaml": rejected})
    missing = [("PGV015", "p.yaml", "/spec/steps/measure/uses")]
    assert [w for w in where(found) if w[0].startswith("PGV")] == (missing if reported else [])


def prompt(template: JsonValue) -> dict[str, JsonValue]:
    return {"lab/processgrid.yaml": package(), "lab/skills/s.yaml": skill(template=template)}


def test_the_file_of_a_file_reference_is_inside_the_package_exists_and_is_text() -> None:
    pointer = "/spec/implementation/template/file"
    assert check(prompt({"file": "../p.md"}), {"lab/p.md": b"Measure."}) == []
    outside = one(check(prompt({"file": "../../p.md"}), {"p.md": b"x"}))
    assert (outside.code, outside.source, outside.pointer) == (
        "PGV018",
        "lab/skills/s.yaml",
        pointer,
    )
    assert outside.message == "The path '../../p.md' leads outside the package."
    assert outside.fix == Fix("Move the file into the package and refer to it there.")
    missing = one(check(prompt({"file": "../q.md"}), {"lab/p.md": b"x"}))
    assert (missing.code, missing.pointer) == ("PGV019", pointer)
    assert missing.message == "The file '../q.md' does not exist."
    assert missing.fix == Fix("Refer to a file that exists in the package, not 'lab/q.md'.")
    directory = one(check(prompt({"file": "../prompts"}), {"lab/prompts/p.md": b"x"}))
    assert directory.message == "The file '../prompts' does not exist (it is a directory)."
    binary = one(check(prompt({"file": "../p.md"}), {"lab/p.md": b"\xff\xfeM"}))
    assert (binary.code, binary.pointer) == ("PGV020", pointer)
    assert binary.message == "The file '../p.md' is not UTF-8 text."
    assert binary.fix == Fix("Save the file as UTF-8.")
    # A manifest named as the template is a file of the package, and text.
    assert check(prompt({"file": "s.yaml"}), {}) == []
    # Without the files, nothing is checked.
    assert check(prompt({"file": "../../p.md"})) == []


def test_a_file_that_need_not_be_text() -> None:
    suite: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "EvalSuite",
        "metadata": {"name": "suite"},
        "spec": {
            "target": {"kind": "process", "uses": "check@^1"},
            "dataset": {"file": "d.jsonl"},
            "judge": {"connection": "judge"},
            "metrics": {
                "m": {
                    "class": "model-judged",
                    "uses": "measure-ph@^1",
                    "threshold": Decimal("0.5"),
                }
            },
        },
    }
    manifests: dict[str, JsonValue] = {"s.yaml": suite, "p.yaml": process(), "k.yaml": skill()}
    # PGV020 does not apply to a dataset; the dataset's own rule reads it as JSON Lines. The world
    # is not well typed (its edges are the subject of other tests): only its files count here.
    found = check(manifests, {"d.jsonl": b"\xff"})
    assert [d for d in found if d.code in ("PGV018", "PGV019", "PGV020")] == []
    assert {d.code for d in found} == {"PGV021", "PGV107"}
