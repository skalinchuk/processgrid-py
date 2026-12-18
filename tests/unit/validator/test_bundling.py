"""Types with what they take from schema files: ``processgrid.core.validator.bundling``."""

import json

import pytest
from tests.unit.validator.manifests import RECORD, package, process, skill
from tests.unit.validator.test_version_rules import OPERATOR, VERSIONS, registry
from tests.unit.validator.worlds import SCHEMAS, Files, check, closed, context_of, where

from processgrid.cli.report import dump_json
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.validity import Declared
from processgrid.core.validator import World, discover, validate
from processgrid.core.validator.bundling import bundle, bundled, definition_at, files_not_given
from processgrid.core.validator.engine import accept
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import declared
from processgrid.core.validator.world import Document

EVERY = [registered.code for registered in discover()]
INPUT = "/spec/input/properties/a"


def typed(schema: JsonValue) -> JsonObject:
    """Return a skill whose input has the member ``a`` of ``schema``."""
    return skill(input_type=closed(a=schema))


def calling(given: JsonValue) -> JsonObject:
    """Return a process whose step calls the skill with ``given``."""
    found = process()
    spec = found["spec"]
    assert isinstance(spec, dict)
    steps = spec["steps"]
    assert isinstance(steps, dict)
    step = steps["measure"]
    assert isinstance(step, dict)
    step["with"] = given
    return found


def found(manifests: dict[str, JsonValue], files: Files) -> list[tuple[str, str | None, str]]:
    return where(check(EVERY, manifests, files=files))


def text(value: JsonValue) -> bytes:
    return json.dumps(value).encode()


def one(context_files: Files, schema: JsonValue) -> tuple[object, Manifest]:
    context = context_of({"s.yaml": typed(schema)}, files=context_files)
    manifest = next(m for m in context.manifests if m.source == "s.yaml")
    return context, manifest


def test_two_files_whose_roots_refer_to_each_other_make_a_recursion() -> None:
    """It is reported at the reference of the manifest, naming the file as the author wrote it."""
    files: Files = {"a.schema.json": text({"$ref": "b.schema.json"})}
    files = {**files, "b.schema.json": text({"$ref": "a.schema.json"})}
    diagnostics = check(EVERY, {"s.yaml": typed({"$ref": "a.schema.json"})}, files=files)
    assert where(diagnostics) == [("PGV007", "s.yaml", f"{INPUT}/$ref")]
    assert diagnostics[0].message == (
        "The reference 'a.schema.json' makes a recursion that is not guarded."
    )
    # Through a union and the definitions of two files.
    files = {
        "a.schema.json": text({"$defs": {"L": {"$ref": "b.schema.json#/$defs/M"}}}),
        "b.schema.json": text(
            {"$defs": {"M": {"anyOf": [{"type": "null"}, {"$ref": "a.schema.json#/$defs/L"}]}}}
        ),
    }
    diagnostics = check(EVERY, {"s.yaml": typed({"$ref": "a.schema.json#/$defs/L"})}, files=files)
    assert where(diagnostics) == [("PGV007", "s.yaml", f"{INPUT}/$ref")]
    assert "'a.schema.json#/$defs/L'" in diagnostics[0].message


def test_a_recursion_through_a_file_that_is_guarded_is_a_type() -> None:
    node: JsonObject = {"$ref": "node.schema.json"}
    files: Files = {"node.schema.json": text(closed(next={"type": "array", "items": node}))}
    assert found({"s.yaml": typed(node)}, files) == []
    context, manifest = one(files, node)
    kept = declared(context, manifest, "/spec/input")  # type: ignore[arg-type]
    assert kept is not None
    valid = Declared(kept)
    assert valid.admits({"a": {"next": [{"next": []}]}})
    assert not valid.admits({"a": {"next": [{}]}})


def test_a_union_whose_branches_are_in_files_is_checked() -> None:
    """Two branches of one type are not disjoint, though each file is a schema of its own."""
    files: Files = {
        "x.schema.json": text({"type": "string"}),
        "y.schema.json": text({"type": "string"}),
    }
    union: JsonValue = {"anyOf": [{"$ref": "x.schema.json"}, {"$ref": "y.schema.json"}]}
    assert found({"s.yaml": typed(union)}, files) == [("PGV005", "s.yaml", f"{INPUT}/anyOf")]
    written: JsonValue = {"anyOf": [{"type": "string"}, {"type": "string"}]}
    assert found({"s.yaml": typed(written)}, {}) == [("PGV005", "s.yaml", f"{INPUT}/anyOf")]


def test_a_file_that_refers_to_a_file_that_cannot_be_used_is_reported_once() -> None:
    """At the reference of the manifest; nothing that would need the type is reported."""
    files: Files = {"types/a.schema.json": text({"$ref": "b.schema.json#/$defs/B"})}
    caller = calling({"a": 1})
    manifests: dict[str, JsonValue] = {
        "s.yaml": typed({"$ref": "types/a.schema.json"}),
        "p.yaml": caller,
    }
    diagnostics = check(EVERY, manifests, files=files)
    assert where(diagnostics) == [("PGV006", "s.yaml", f"{INPUT}/$ref")]
    assert diagnostics[0].message == (
        "The reference 'types/a.schema.json' does not resolve: the file 'types/a.schema.json'"
        " refers to 'b.schema.json#/$defs/B', and the file 'types/b.schema.json' does not exist."
    )
    files = {**files, "types/b.schema.json": text({"$defs": {"C": {"type": "string"}}})}
    assert [d.message.rpartition(", and ")[2] for d in check(EVERY, manifests, files=files)] == [
        "the file 'types/b.schema.json' has no schema at '#/$defs/B'."
    ]
    files = {**files, "types/b.schema.json": text({"$defs": {"B": {"type": "string"}}})}
    assert found(manifests, files) == [("PGV021", "p.yaml", "/spec/steps/measure/with")]


def test_a_definition_of_a_file_may_itself_be_in_another_file() -> None:
    files: Files = {
        "a.schema.json": text({"$defs": {"A": {"$ref": "b.schema.json"}}}),
        "b.schema.json": text(RECORD),
        "c.schema.json": text({"$ref": "a.schema.json#/$defs/A"}),
    }
    assert found({"s.yaml": typed({"$ref": "a.schema.json#/$defs/A"})}, files) == []
    assert found({"s.yaml": typed({"$ref": "c.schema.json"})}, files) == []


def test_the_definitions_of_the_type_keep_their_names() -> None:
    schema: JsonObject = {
        **closed(a={"$ref": "#/$defs/file0"}, b={"$ref": "#/$defs/B"}),
        "$defs": {"file0": {"type": "integer"}, "B": {"$ref": "x.schema.json"}},
    }
    files: Files = {"x.schema.json": text({"type": "string"})}
    context = context_of({"s.yaml": skill(input_type=schema)}, files=files)
    manifest = next(m for m in context.manifests if m.source == "s.yaml")
    kept = bundle(context, manifest, "/spec/input")
    assert kept.type is not None
    assert kept.carried == frozenset({"file0_____"})
    valid = Declared(kept.type)
    assert valid.admits({"a": 1, "b": "x"})
    assert not valid.admits({"a": "x", "b": "x"})
    spec = bundled(context, manifest)["spec"]
    assert isinstance(spec, dict)
    assert spec["input"] == kept.type.document


def test_a_type_of_a_package_that_another_depends_on() -> None:
    """The edge into a skill of a dependency is checked against the type in its file."""
    tools: JsonObject = package("tools", exports={"skills": ["measure-ph"]})
    lab: JsonObject = package("lab", dependencies={"tools": "^1"})
    caller = calling({"vialId": 7})
    world = World.from_packages(
        {
            "tools": {
                "processgrid.yaml": dump_json(tools).encode(),
                "skills/s.yaml": dump_json(
                    skill(input_type={"$ref": "types/v.schema.json"})
                ).encode(),
                "skills/types/v.schema.json": text(RECORD),
            },
            "lab": {
                "processgrid.yaml": dump_json(lab).encode(),
                "p.yaml": dump_json(caller).encode(),
            },
        }
    )
    assert where(validate(world, SCHEMAS)) == [("PGV021", "lab/p.yaml", "/spec/steps/measure/with")]


def test_without_the_files_a_type_in_a_file_is_not_checked_and_that_is_said() -> None:
    manifests: dict[str, JsonValue] = {"s.yaml": typed({"$ref": "a.schema.json"})}
    assert check(EVERY, manifests) == []
    context, _ = accept(World.from_case({"manifests": manifests}), SCHEMAS)
    assert list(files_not_given(context)) == [("s.yaml", ("a.schema.json",))]
    prompt = skill(template={"file": "t.md"})
    context, _ = accept(World.from_case({"manifests": {"t.yaml": prompt}}), SCHEMAS)
    assert list(files_not_given(context)) == [("t.yaml", ("t.md",))]
    context, _ = accept(World.from_case({"manifests": manifests, "files": {}}), SCHEMAS)
    assert list(files_not_given(context)) == []
    # Inside a package the files are given; outside every one, they are not.
    written = dump_json(typed({"$ref": "a.schema.json"})).encode()
    world = World.from_packages(
        {"lab": {"processgrid.yaml": dump_json(package()).encode(), "s.yaml": written}},
        outside=[Document("loose.yaml", written)],
    )
    context, _ = accept(world, SCHEMAS)
    assert list(files_not_given(context)) == [("loose.yaml", ("a.schema.json",))]


def test_a_breaking_change_to_a_type_in_a_file_is_found() -> None:
    new = skill(version="1.1.0", input_type={"$ref": "operator.schema.json"})
    entries = registry(
        (skill(version="1.0.0"), "released"),
        (new, "verified"),
        to=("Skill", "measure-ph", "1.1.0", "released"),
    )
    files: Files = {"operator.schema.json": text(OPERATOR)}
    codes = [d.code for d in check(VERSIONS, {"a.yaml": new}, files=files, registry=entries)]
    assert "PGV062" in codes
    # A type of an earlier version that refers to a file is not compared: none is given.
    old = skill(version="1.0.0", input_type={"$ref": "operator.schema.json"})
    entries = registry(
        (old, "released"),
        (new, "verified"),
        to=("Skill", "measure-ph", "1.1.0", "released"),
    )
    codes = [d.code for d in check(VERSIONS, {"a.yaml": new}, files=files, registry=entries)]
    assert "PGV062" not in codes


@pytest.mark.parametrize(
    ("pointer", "name"),
    [("/$defs/file0/properties/a", "file0"), ("/$defs", ""), ("/properties/a", ""), ("", "")],
)
def test_the_definition_that_a_pointer_lies_in(pointer: str, name: str) -> None:
    assert definition_at(pointer) == name
