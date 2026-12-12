"""The model generator types every profile schema and refuses any construct outside it."""

import importlib.util
import io
import json
import sys
import tarfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import TypeAdapter, ValidationError

from generate_models import (
    OUTPUT,
    Generator,
    OutsideProfileError,
    Place,
    examples,
    generate,
    load,
    main,
    pascal,
    snake,
)
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import Canonical, canonical
from vendor_spec import ENVIRONMENT, TARGET, sha256

META = "profiles/json-schema-profile.schema.json"
THING = "schemas/thing.schema.json"
STEP = "schemas/steps/stop.schema.json"
TRIGGER = "schemas/triggers/clock.schema.json"
COMMON = "schemas/common/name.schema.json"

THING_SCHEMA: JsonObject = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://example.org/thing.schema.json",
    "title": "Thing",
    "description": "A thing, with a description that says what it is.",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "apiVersion": {"const": "example/v1"},
        "kind": {"const": "Thing"},
        "displayName": {"$ref": "common/name.schema.json", "description": "Its name."},
        "count": {"type": "integer", "minimum": 0},
        "ratio": {"type": ["number", "null"], "maximum": 1},
        "flag": {"type": "boolean"},
        "nothing": {"type": "null"},
        "mode": {"enum": ["fast", "slow", None]},
        "anything": {},
        "labels": {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "propertyNames": {"type": "string", "pattern": "^[a-z]+$"},
        },
        "pair": {
            "type": "array",
            "prefixItems": [{"type": "string"}, {"type": "integer"}],
            "items": False,
        },
        "rest": {
            "type": "array",
            "prefixItems": [{"type": "string"}],
            "items": {"type": "integer"},
        },
        "list": {"type": ["array", "null"], "items": {"type": "string"}, "uniqueItems": True},
        "steps": {"type": "array", "items": {"$ref": "#/$defs/step"}},
        "shape": {"$ref": f"../{META}"},
        "extra": {"type": "object", "additionalProperties": True},
        "class": {"type": "string"},
        "model_name": {"type": "string"},
        "half": {"const": Decimal("0.5")},
    },
    "required": ["apiVersion", "kind", "count"],
    "$defs": {
        "step": {
            "anyOf": [
                {"$ref": "steps/stop.schema.json"},
                {"$ref": "#/$defs/go"},
                {"type": "string"},
            ]
        },
        "go": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"kind": {"const": "go"}, "to": {"type": "string"}},
            "required": ["kind"],
        },
        "single": {"oneOf": [{"$ref": "#/$defs/go"}, {"type": "integer"}]},
    },
}
STEP_SCHEMA: JsonObject = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"kind": {"const": "stop"}, "code": {"type": "integer"}},
    "required": ["kind"],
}
TRIGGER_SCHEMA: JsonObject = {
    "type": "object",
    "additionalProperties": True,
    "properties": {"type": {"const": "clock"}},
    "required": ["type"],
}
NAME_SCHEMA: JsonObject = {"type": "string", "minLength": 1, "maxLength": 63}
INDEX = {
    "thing": THING,
    "name": COMMON,
    "step-stop": STEP,
    "trigger-clock": TRIGGER,
    "json-schema-profile": META,
}


def write_spec(root: Path, schemas: dict[str, JsonValue], index: dict[str, str]) -> Path:
    """Write vendored data of ``schemas`` with the index ``index``; return its directory."""
    files: dict[str, JsonValue] = {**schemas, "schemas/index.json": dict[str, JsonValue](index)}
    for path, schema in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        written = canonical(schema)
        assert isinstance(written, Canonical)
        (root / path).write_bytes(written.data)
    (root / "MANIFEST.json").write_text(json.dumps({"specVersion": "9.8.7"}))
    return root


def spec_of(root: Path) -> Path:
    return write_spec(
        root,
        {
            THING: THING_SCHEMA,
            STEP: STEP_SCHEMA,
            TRIGGER: TRIGGER_SCHEMA,
            COMMON: NAME_SCHEMA,
            META: {},
        },
        INDEX,
    )


@pytest.fixture
def generated(tmp_path: Path) -> Iterator[ModuleType]:
    """Import the module generated from the sample schemas."""
    output = tmp_path / "sample_models.py"
    assert main(["--spec", str(spec_of(tmp_path / "spec")), "--output", str(output)]) == 0
    spec = importlib.util.spec_from_file_location("sample_models", output)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sample_models"] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules["sample_models"]


def member(value: object, name: str) -> object:
    """Return the member ``name`` of a model of a module generated at run time."""
    return getattr(value, name)


def build(module: ModuleType, name: str, data: JsonValue) -> object:
    adapter = TypeAdapter[object](module.SCHEMAS[name])
    return adapter.validate_python(data)


# --- The vendored specification ----------------------------------------------------------------


def test_the_committed_module_is_what_the_vendored_data_generates() -> None:
    assert generate(TARGET) == OUTPUT.read_text(encoding="utf-8")


def test_a_hand_edited_generated_line_fails_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "_generated.py"
    output.write_text(
        OUTPUT.read_text().replace("    code: DiagnosticCode\n", "    code: str\n", 1)
    )
    assert output.read_text() != OUTPUT.read_text()
    assert main(["--check", "--output", str(output)]) == 1
    assert "_generated.py differs" in capsys.readouterr().out
    assert main(["--check", "--output", str(tmp_path / "absent.py")]) == 1
    assert "absent.py is missing" in capsys.readouterr().out


def test_the_check_passes_and_prints_the_count(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--check"]) == 0
    output = capsys.readouterr().out
    assert output.startswith("models: ")
    assert int(output.split()[1]) >= 100
    assert output.endswith("_generated.py matches\n")


# --- What a profile schema becomes -------------------------------------------------------------


def test_a_closed_record_becomes_a_frozen_model_without_other_members(
    generated: ModuleType,
) -> None:
    thing = build(generated, "thing", {"apiVersion": "example/v1", "kind": "Thing", "count": 3})
    assert type(thing).__name__ == "Thing"
    with pytest.raises(ValidationError, match="frozen"):
        setattr(thing, "count", 4)  # noqa: B010 - the model is built at run time
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        build(generated, "thing", {"apiVersion": "example/v1", "kind": "Thing", "count": 1, "x": 1})
    with pytest.raises(ValidationError, match="Field required"):
        build(generated, "thing", {"apiVersion": "example/v1", "kind": "Thing"})


def test_members_keep_their_names_in_the_manifest(generated: ModuleType) -> None:
    fields = generated.Thing.model_fields
    assert fields["api_version"].alias == "apiVersion"
    assert fields["display_name"].alias == "displayName"
    assert fields["class_"].alias == "class"
    assert fields["model_name_"].alias == "model_name"
    assert fields["count"].alias is None


def test_scalars_are_typed_with_exact_numbers(generated: ModuleType) -> None:
    data: JsonObject = {
        "apiVersion": "example/v1",
        "kind": "Thing",
        "count": 2,
        "ratio": Decimal("0.25"),
        "flag": True,
        "nothing": None,
        "mode": None,
        "anything": [1, "x", None],
        "labels": {"a": "b"},
        "pair": ["a", 1],
        "rest": ["a", 1, 2],
        "list": None,
        "shape": {"type": "string"},
        "extra": {"open": 1},
        "half": Decimal("0.5"),
    }
    thing = build(generated, "thing", data)
    ratio = member(thing, "ratio")
    assert ratio == Decimal("0.25")
    assert isinstance(ratio, Decimal)
    assert member(thing, "pair") == ("a", 1)
    assert member(member(thing, "extra"), "model_extra") == {"open": 1}
    with pytest.raises(ValidationError):
        build(generated, "thing", {**data, "mode": "other"})
    with pytest.raises(ValidationError):
        build(generated, "thing", {**data, "pair": ["a", 1, 2]})


def test_object_branches_of_a_union_are_told_apart_by_their_constant(
    generated: ModuleType,
) -> None:
    thing = build(
        generated,
        "thing",
        {
            "apiVersion": "example/v1",
            "kind": "Thing",
            "count": 0,
            "steps": [{"kind": "stop", "code": 1}, {"kind": "go", "to": "x"}, "plain"],
        },
    )
    steps = TypeAdapter(tuple[object, ...]).validate_python(member(thing, "steps"))
    assert [type(step).__name__ for step in steps] == ["StepStop", "ThingGo", "str"]
    source = (Path(generated.__file__ or "")).read_text()
    assert 'Field(discriminator="kind")' in source


def test_the_registries_name_every_schema_step_kind_and_trigger_type(
    generated: ModuleType,
) -> None:
    assert set(generated.SCHEMAS) == set(INDEX)
    assert generated.SCHEMAS["json-schema-profile"] is generated.SchemaDocument
    assert dict(generated.MANIFEST_KINDS) == {"Thing": generated.Thing}
    assert dict(generated.STEP_KINDS) == {"stop": generated.StepStop}
    assert dict(generated.TRIGGER_TYPES) == {"clock": generated.TriggerClock}


def test_a_definition_that_is_no_record_becomes_a_type_alias(generated: ModuleType) -> None:
    assert build(generated, "name", "abc") == "abc"
    assert generated.ThingSingle.__value__ is not None


# --- Refusals ------------------------------------------------------------------------------------


def refusal(schema: JsonValue, *others: tuple[str, JsonValue]) -> str:
    """Return why the generator refuses ``schema`` as the only schema of the index."""
    schemas: dict[str, JsonObject] = {}
    for path, other in ((THING, schema), *others):
        assert isinstance(other, dict)
        schemas[path] = other
    with pytest.raises(OutsideProfileError) as caught:
        Generator(schemas, {"thing": THING}).module("1")
    return str(caught.value)


def record(**properties: JsonValue) -> JsonObject:
    return {"type": "object", "additionalProperties": False, "properties": properties}


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        (record(a={"allOf": [{"type": "string"}]}), "/properties/a: allOf is outside"),
        (record(a={"not": {"type": "string"}}), "not is outside"),
        (record(a={"type": "string", "unevaluatedProperties": False}), "unevaluatedProperties"),
        (record(a={"if": {}, "then": {}, "type": "string"}), "if, then is outside"),
        (
            {"type": "object", "additionalProperties": False, "patternProperties": {}},
            "patternProperties is outside",
        ),
        (record(a={"type": "string", "format": "x", "minimum": 1}), "minimum is outside"),
        (record(a=True), "a boolean schema"),
        (record(a={"type": ["string", "integer"]}), "is not one name or a nullable pair"),
        (record(a={"type": ["null", "null"]}), "is not one name or a nullable pair"),
        (record(a={"type": 3}), "is not one name or a nullable pair"),
        (record(a={"type": "object"}), "an object schema without additionalProperties"),
        (record(a={"type": "date"}), "unknown type 'date'"),
        (record(a={"$ref": 1}), "$ref is not a string"),
        (record(a={"$ref": "#/properties/b"}), "is not of a profile form"),
        (record(a={"$ref": "#/$defs/a/b"}), "is not of a profile form"),
        (record(a={"$ref": "other.json"}), "names no schema file"),
        (record(a={"$ref": "../../../x.schema.json"}), "leads outside the root"),
        (record(a={"$ref": "#/$defs/absent"}), "has no definition 'absent'"),
        (record(a={"$ref": "absent.schema.json"}), "which is not vendored"),
        (record(a={"$ref": f"../{META}#/$defs/x"}), "a definition of the meta-schema"),
        (record(a={"anyOf": [{"type": "string"}]}), "fewer than two branches"),
        (record(a={"anyOf": [True, {"type": "string"}]}), "a boolean schema"),
        (record(a={"minLength": 1}), "without a type"),
        (record(a={"$defs": {}}), "only at the root"),
        (record(a={"enum": []}), "enum is not a non-empty array"),
        (record(a={"const": {"x": 1}}), "a literal must be a scalar"),
        (
            record(a={"const": "ok", "maxLength": 1}),
            "/properties/a: maxLength is outside the type profile here",
        ),
        (
            record(a={"enum": ["a", "b"], "minimum": 1, "pattern": "a"}),
            "/properties/a: minimum, pattern is outside the type profile here",
        ),
        (record(a={"const": 1, "items": {}}), "items is outside the type profile here"),
        (record(a={"type": "array", "items": False}), "items false without prefixItems"),
        (record(a={"type": "array", "prefixItems": []}), "prefixItems is not a non-empty array"),
        (
            record(a={"type": "object", "additionalProperties": {}, "propertyNames": True}),
            "propertyNames beyond",
        ),
        (
            {"type": "object", "additionalProperties": {}, "propertyNames": {"type": "integer"}},
            "propertyNames of another type",
        ),
        (
            {"type": "object", "additionalProperties": False, "properties": [], "required": []},
            "properties or required has the wrong form",
        ),
        (
            {"type": "object", "additionalProperties": False, "required": ["a"]},
            "'a' is required but not declared",
        ),
        (
            {
                "$ref": "#/$defs/a",
                "$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}},
            },
            "unguarded cycle",
        ),
    ],
)
def test_a_construct_outside_the_profile_is_refused_with_its_place(
    schema: JsonValue, message: str
) -> None:
    assert message in refusal(schema)
    assert THING in refusal(schema)


def test_object_branches_without_a_shared_constant_are_refused() -> None:
    branch: JsonObject = {**record(kind={"const": "a"}), "required": ["kind"]}
    other: JsonObject = {**record(sort={"const": "b"}), "required": ["sort"]}
    same: JsonObject = {**record(kind={"const": "a"}), "required": ["kind"]}
    for second in (other, same):
        schema: JsonObject = {
            **record(a={"anyOf": [{"$ref": "#/$defs/x"}, {"$ref": "#/$defs/y"}]}),
            "$defs": {"x": branch, "y": second},
        }
        assert "are not discriminated" in refusal(schema)


def test_a_reference_cycle_through_unions_is_refused() -> None:
    schema: JsonObject = {
        **record(a={"anyOf": [{"$ref": "#/$defs/x"}, {"type": "string"}]}),
        "$defs": {"x": {"$ref": "#/$defs/y"}, "y": {"$ref": "#/$defs/x"}},
    }
    assert "unguarded cycle" in refusal(schema)


def test_the_allof_of_an_input_schema_fails_the_generator(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schema = record(a={"allOf": [{"type": "string"}, {"maxLength": 3}]})
    spec = write_spec(tmp_path, {THING: schema}, {"thing": THING})
    assert main(["--spec", str(spec), "--output", str(tmp_path / "out.py")]) == 1
    output = capsys.readouterr().out
    assert f"models: {THING}#/properties/a: allOf is outside the type profile" in output
    assert not (tmp_path / "out.py").exists()


def test_a_literal_with_a_keyword_of_another_kind_fails_the_generator(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schema: JsonObject = {**record(a={"type": "string"}), "$defs": {}}
    schema["$defs"] = {"name": {"const": "ok", "maxLength": 1}}
    schema["properties"] = {"a": {"$ref": "#/$defs/name"}}
    spec = write_spec(tmp_path, {THING: schema}, {"thing": THING})
    assert main(["--spec", str(spec), "--output", str(tmp_path / "out.py")]) == 1
    output = capsys.readouterr().out
    assert f"models: {THING}#/$defs/name: maxLength is outside the type profile here" in output
    assert not (tmp_path / "out.py").exists()


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({}, "index.json is missing"),
        ({"schemas/index.json": {}}, "names no schema"),
        ({"schemas/index.json": {"thing": THING}}, "is named but not vendored"),
        ({"schemas/index.json": {"thing": THING}, THING: []}, "is not a schema object"),
        ({"schemas/index.json": {"thing": THING}, THING: "{"}, "is not JSON"),
        (
            {"schemas/index.json": {"thing": THING}, THING: {"$ref": "other.schema.json"}},
            "schemas/other.schema.json is named but not vendored",
        ),
    ],
)
def test_missing_or_malformed_input_is_refused(
    tmp_path: Path, files: dict[str, JsonValue], message: str
) -> None:
    for path, content in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content)
        (tmp_path / path).write_text(text)
    (tmp_path / "MANIFEST.json").write_text(json.dumps({"specVersion": "1"}))
    with pytest.raises(OutsideProfileError, match=message):
        load(tmp_path)


def test_vendored_data_without_a_version_is_refused(tmp_path: Path) -> None:
    write_spec(tmp_path, {THING: NAME_SCHEMA}, {"thing": THING})
    (tmp_path / "MANIFEST.json").write_text("{}")
    with pytest.raises(OutsideProfileError, match="records no version"):
        load(tmp_path)


def test_references_are_followed_across_files(tmp_path: Path) -> None:
    schema = record(a={"$ref": "./common/../common/name.schema.json#/$defs/short"})
    write_spec(
        tmp_path,
        {THING: schema, COMMON: {"$defs": {"short": {"type": "string"}}, "type": "string"}},
        {"thing": THING},
    )
    _, _, schemas = load(tmp_path)
    assert set(schemas) == {THING, COMMON}


# --- Names ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("apiVersion", "api_version"),
        ("class", "class_"),
        ("model_config", "model_config_"),
        ("model_fields", "model_fields_"),
        ("3d", "m_3d"),
        ("a-b c", "a_b_c"),
        ("--", "member"),
        ("HTTPStatus", "httpstatus"),
    ],
)
def test_member_names_become_identifiers(text: str, name: str) -> None:
    assert snake(text) == name


def test_names_are_pascal_case_and_never_taken_twice() -> None:
    assert pascal("eval-suite") == "EvalSuite"
    assert pascal("connection type.declarations") == "ConnectionTypeDeclarations"
    generator = Generator({}, {})
    assert generator.claim("Thing") == "Thing"
    assert generator.claim("Thing") == "Thing2"
    assert generator.claim("Thing") == "Thing3"
    assert generator.claim("Literal") == "LiteralSchema"
    assert generator.claim("3d") == "Schema3d"


def test_a_place_is_a_file_and_an_escaped_pointer() -> None:
    assert (
        str(Place("a.json", "").child("properties", "x/y~z", 2)) == "a.json#/properties/x~1y~0z/2"
    )


# --- Examples ------------------------------------------------------------------------------------


def example_archive(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, Path]:
    """Write an archive of ``files`` and vendored data pinning it; return both paths."""
    archive = tmp_path / "processgrid-spec-9.8.7.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"processgrid-spec-9.8.7/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    target = tmp_path / "_spec"
    target.mkdir()
    (target / "MANIFEST.json").write_text(
        json.dumps({"archiveSha256": sha256(archive.read_bytes())})
    )
    return archive, target


LOCKFILE = b"lockfileVersion: 1\npackage: lab\npackages: {}\nreferences: []\n"


def test_every_example_loads_into_its_model_and_is_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive, target = example_archive(
        tmp_path,
        {
            "examples/valid/name/short.yaml": b"abc\n",
            "examples/valid/name/long.json": b'"abcdef"',
            "examples/valid/name/README.md": b"# not an example\n",
            "examples/invalid/name/number.yaml": b"1\n",
            "examples/packages/lab/processgrid.lock": LOCKFILE,
            "examples/packages/lab/types/a.schema.json": b"{}",
            "examples/README.md": b"# Examples\n",
        },
    )
    report = examples(archive, target)
    assert (report.valid, report.packaged, report.failures) == (2, 1, [])
    assert report.models == {"Name", "Lockfile"}
    assert main(["examples", str(archive), "--spec", str(target)]) == 0
    assert "2 valid examples and 1 package manifests loaded into 2 models, 0 failed" in (
        capsys.readouterr().out
    )


def test_an_example_that_does_not_load_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive, target = example_archive(
        tmp_path,
        {
            "examples/valid/name/number.yaml": b"1\n",
            "examples/valid/name/broken.yaml": b"a: [\n",
            "examples/valid/unknown/x.yaml": b"x\n",
            "examples/packages/lab/x.yaml": b"kind: Unknown\n",
            "examples/packages/lab/y.yaml": b"- a list\n",
        },
    )
    report = examples(archive, target)
    assert report.loaded == 0
    assert len(report.failures) == 5
    assert main(["examples", str(archive), "--spec", str(target)]) == 1
    output = capsys.readouterr().out
    assert "0 failed" not in output
    assert "examples/valid/unknown/x.yaml: no model for 'unknown'" in output
    assert "examples/packages/lab/x.yaml: no model for 'Unknown'" in output
    assert "examples/packages/lab/y.yaml: no model for 'None'" in output


def test_an_archive_without_examples_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive, target = example_archive(tmp_path, {"README.md": b"# Nothing\n"})
    assert main(["examples", str(archive), "--spec", str(target)]) == 1
    output = capsys.readouterr().out
    assert "0 valid examples and 0 package manifests" in output
    assert "no example was loaded" in output


def test_examples_need_the_pinned_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    archive, target = example_archive(tmp_path, {"README.md": b"x"})
    (target / "MANIFEST.json").write_text(json.dumps({"archiveSha256": "0" * 64}))
    assert main(["examples", str(archive), "--spec", str(target)]) == 1
    assert "not the pinned one" in capsys.readouterr().out
    monkeypatch.delenv(ENVIRONMENT, raising=False)
    assert main(["examples", "--spec", str(target)]) == 1
    assert "no archive" in capsys.readouterr().out
