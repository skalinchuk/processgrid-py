"""The content that digests cover, found in the world of a validation."""

import json

import pytest
from tests.unit.test_digests import (
    EXAMPLE_2,
    EXAMPLE_2_DIGEST,
    EXAMPLE_3,
    EXAMPLE_3_DIGEST,
    TARE_PY,
    UNITS_PY,
    VERDICT_SCHEMA,
)
from tests.unit.validator.manifests import package, skill
from tests.unit.validator.worlds import Files, context_of

from processgrid.core._json import JsonValue
from processgrid.core.digests import file_digest, manifest_digest, package_digest
from processgrid.core.validator import Link
from processgrid.core.validator.content import (
    digest_of,
    normalise,
    package_digest_of,
    referred_files,
    referred_paths,
    schema_files,
)
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Manifest


def manifest(context: Context, source: str) -> Manifest:
    return next(m for m in context.manifests if m.source == source)


def test_the_digest_of_the_worked_example_with_a_type_in_a_file() -> None:
    files: Files = {"m.yaml": EXAMPLE_2.encode(), "types/verdict.schema.json": VERDICT_SCHEMA}
    context = context_of({}, files=files)
    assert digest_of(context, manifest(context, "m.yaml")) == EXAMPLE_2_DIGEST


def test_the_digest_of_the_worked_example_of_a_code_skill() -> None:
    files: Files = {
        "skills/tare.yaml": EXAMPLE_3.encode(),
        "src/bench/tare.py": TARE_PY,
        "src/bench/units.py": UNITS_PY,
    }
    context = context_of({}, files=files)
    assert digest_of(context, manifest(context, "skills/tare.yaml")) == EXAMPLE_3_DIGEST


def typed(reference: str) -> JsonValue:
    return skill(input_type={"$ref": reference})


def test_a_schema_file_that_refers_to_others_brings_them_in() -> None:
    outer = json.dumps(
        {
            "type": "object",
            "properties": {"a": {"$ref": "../shared/a.schema.json#/$defs/A"}},
            "additionalProperties": False,
        }
    ).encode()
    shared = b'{"$defs": {"A": {"$ref": "./b.schema.json"}}, "type": "number"}'
    files: Files = {
        "skills/types/o.schema.json": outer,
        "skills/shared/a.schema.json": shared,
        "skills/shared/b.schema.json": b'{"type": "string"}',
        "skills/shared/link.schema.json": Link("b.schema.json"),
    }
    manifests: dict[str, JsonValue] = {
        "skills/a.yaml": typed("./types/o.schema.json"),
        "skills/b.yaml": skill(
            input_type={
                "type": "object",
                "properties": {
                    "x": {"$ref": "types/o.schema.json"},
                    "y": {"$ref": "shared/link.schema.json"},
                    "z": {"$ref": "shared/a.schema.json"},
                },
                "additionalProperties": False,
            }
        ),
    }
    context = context_of(manifests, files=files)
    assert referred_files(context, manifest(context, "skills/a.yaml")) == {
        "types/o.schema.json": outer,
        "shared/a.schema.json": shared,
        "shared/b.schema.json": b'{"type": "string"}',
    }
    assert referred_paths(context, manifest(context, "skills/b.yaml")) == (
        "types/o.schema.json",
        "shared/link.schema.json",
        "shared/a.schema.json",
    )
    found = referred_files(context, manifest(context, "skills/b.yaml"))
    assert found is not None
    assert sorted(found) == [
        "shared/a.schema.json",
        "shared/b.schema.json",
        "shared/link.schema.json",
        "types/o.schema.json",
    ]
    assert found["shared/link.schema.json"] == b'{"type": "string"}'
    one = manifest(context, "skills/a.yaml")
    expected = manifest_digest(one.value, referred_files(context, one))
    assert digest_of(context, one) == expected


def test_a_schema_file_deeper_down_is_read_from_its_own_directory() -> None:
    files: Files = {
        "types/a/o.schema.json": b'{"$ref": "p.schema.json"}',
        "types/a/p.schema.json": b'{"type": "string"}',
    }
    context = context_of({"a.yaml": typed("types/a/o.schema.json")}, files=files)
    assert referred_files(context, manifest(context, "a.yaml")) == files


def test_a_file_written_twice_is_read_once_and_the_rest_still_read() -> None:
    twice = skill(input_type={"$ref": "t.schema.json"}, template={"file": "p.txt"})
    spec = twice["spec"]
    assert isinstance(spec, dict)
    spec["output"] = {"$ref": "t.schema.json"}
    files: Files = {"t.schema.json": b'{"type": "string"}', "p.txt": b"Prompt."}
    context = context_of({"a.yaml": twice}, files=files)
    assert referred_files(context, manifest(context, "a.yaml")) == files


def test_a_file_outside_the_package_of_the_manifest_is_not_found() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(),
        "lab/skills/a.yaml": typed("../../t.schema.json"),
    }
    context = context_of(manifests, files={"t.schema.json": b"{}"})
    assert referred_files(context, manifest(context, "lab/skills/a.yaml")) is None


def test_each_manifest_has_its_own_digest() -> None:
    context = context_of({"a.yaml": skill("a"), "b.yaml": skill("b")})
    assert digest_of(context, manifest(context, "a.yaml")) == manifest_digest(skill("a"))
    assert digest_of(context, manifest(context, "b.yaml")) == manifest_digest(skill("b"))


def test_a_file_that_is_no_json_schema_is_covered_as_bytes() -> None:
    files: Files = {"t.schema.json": b"not json", "p.json": b'{"$ref": "u.schema.json"}'}
    context = context_of({"a.yaml": typed("t.schema.json")}, files=files)
    assert referred_files(context, manifest(context, "a.yaml")) == {"t.schema.json": b"not json"}
    prompt: dict[str, JsonValue] = {
        "a.yaml": skill(template={"file": "p.json"}),
    }
    context = context_of(prompt, files=files)
    assert referred_files(context, manifest(context, "a.yaml")) == {"p.json": files["p.json"]}


@pytest.mark.parametrize(
    ("files", "reference"),
    [
        ({}, "t.schema.json"),
        ({"t.schema.json": b'{"$ref": "u.schema.json"}'}, "t.schema.json"),
        ({"t.schema.json": b"{}"}, "../t.schema.json"),
        (None, "t.schema.json"),
    ],
)
def test_a_digest_is_not_known_when_a_file_cannot_be_found(
    files: Files | None, reference: str
) -> None:
    context = context_of({"a.yaml": typed(reference)}, files=files)
    one = manifest(context, "a.yaml")
    assert referred_files(context, one) is None
    assert digest_of(context, one) is None


def test_a_digest_is_not_known_for_a_file_given_already_read() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": typed("m.schema.json"),
        "m.schema.json": skill("other"),
    }
    context = context_of(manifests, files={})
    assert digest_of(context, manifest(context, "a.yaml")) is None


def test_a_manifest_that_refers_to_no_file_has_a_digest_without_the_files() -> None:
    context = context_of({"a.yaml": skill()})
    one = manifest(context, "a.yaml")
    assert referred_files(context, one) == {}
    assert digest_of(context, one) == manifest_digest(skill())
    inexact = skill(input_type={"type": "integer", "maximum": 9007199254740993})
    context = context_of({"a.yaml": inexact})
    assert digest_of(context, manifest(context, "a.yaml")) is None


def test_the_schema_files_of_a_schema() -> None:
    schema: JsonValue = {
        "$ref": "a.json#/x",
        "$defs": {"D": {"$ref": "b.json"}},
        "properties": {"p": {"$ref": "#/$defs/D"}},
        "anyOf": [{"$ref": "c.json"}],
        "items": {"$ref": "d.json"},
        "const": {"$ref": "e.json"},
        "oneOf": [{"$ref": "f.json"}],
        "prefixItems": [{"$ref": "g.json"}],
        "additionalProperties": {"$ref": "h.json"},
        "propertyNames": {"$ref": "i.json"},
    }
    assert list(schema_files(schema)) == [
        *("a.json", "b.json", "c.json", "d.json"),
        *("f.json", "g.json", "h.json", "i.json"),
    ]
    assert list(schema_files({"properties": 1, "anyOf": 1, "items": 1, "$ref": 2})) == []
    assert list(schema_files([{"$ref": "a.json"}])) == []


@pytest.mark.parametrize(
    ("path", "normal"),
    [
        ("a/./b", "a/b"),
        ("a//b/", "a/b"),
        ("a/../b", "b"),
        ("../a/../../b", "../../b"),
        ("../../a", "../../a"),
        ("a/b/../..", ""),
    ],
)
def test_a_path_is_normalised_lexically(path: str, normal: str) -> None:
    assert normalise(path) == normal


def test_the_digest_of_a_package() -> None:
    descriptor = package("units")
    files: Files = {
        "units/skills/a.yaml": json.dumps(skill()).encode(),
        "units/docs/guide.md": b"Guide.",
        "units/docs/latest.md": Link("guide.md"),
        "units/.git/config": b"hidden",
        "units/processgrid.lock": b"lock",
        "units/inner/x.md": b"inner",
        "other.md": b"outside",
    }
    manifests: dict[str, JsonValue] = {
        "units/processgrid.yaml": descriptor,
        "units/inner/processgrid.yaml": package("inner"),
    }
    context = context_of(manifests, files=files)
    expected = package_digest(
        descriptor,
        {
            "skills/a.yaml": files["units/skills/a.yaml"],  # type: ignore[dict-item]
            "docs/guide.md": b"Guide.",
        },
    )
    assert package_digest_of(context, context.resolver.packages["units"]) == expected
    inner = context.resolver.packages["units/inner"]
    assert package_digest_of(context, inner) == package_digest(package("inner"), {"x.md": b"inner"})
    assert file_digest(b"x") != expected


def test_the_digest_of_a_package_at_the_top() -> None:
    files: Files = {"a.md": b"A."}
    context = context_of({"processgrid.yaml": package()}, files=files)
    assert package_digest_of(context, context.resolver.packages[""]) == package_digest(
        package(), {"a.md": b"A."}
    )


def test_the_digest_of_a_package_is_not_always_known() -> None:
    manifests: dict[str, JsonValue] = {"lab/processgrid.yaml": package(), "lab/a.yaml": skill()}
    context = context_of(manifests, files={})
    assert package_digest_of(context, context.resolver.packages["lab"]) is None
    context = context_of({"lab/processgrid.yaml": package()})
    assert package_digest_of(context, context.resolver.packages["lab"]) is None
    rejected: dict[str, JsonValue] = {"lab/processgrid.yaml": {"kind": "Package"}}
    context = context_of(rejected, files={})
    assert package_digest_of(context, context.resolver.packages["lab"]) is None
    inexact = package(effects={"lab/x": {"description": "x", "n": 9007199254740993}})
    context = context_of({"lab/processgrid.yaml": inexact}, files={})
    assert package_digest_of(context, context.resolver.packages["lab"]) is None
    wide: JsonValue = {"type": "integer", "maximum": 9007199254740993}
    declared = package(
        triggerTypes={"lab/tick": {"description": "T.", "config": wide, "context": {}}}
    )
    context = context_of({"lab/processgrid.yaml": declared}, files={})
    assert context.resolver.packages["lab"].descriptor is not None
    assert package_digest_of(context, context.resolver.packages["lab"]) is None
    other: dict[str, JsonValue] = {"lab/processgrid.yaml": package(), "b/a.yaml": skill()}
    context = context_of(other, files={})
    assert package_digest_of(context, context.resolver.packages["lab"]) == package_digest(
        package(), {}
    )
