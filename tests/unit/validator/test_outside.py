"""What is reported of a manifest outside every package: the same beside a package as alone."""

import pytest
from tests.unit.validator.manifests import environment, package, skill
from tests.unit.validator.test_suites import lines, suite
from tests.unit.validator.worlds import SCHEMAS, where

from processgrid.cli.report import dump_json
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, read_yaml
from processgrid.core.validator import Document, World, validate
from processgrid.core.validator.content import referred_files
from processgrid.core.validator.engine import accept
from processgrid.core.validator.extensions import type_root

FILES = {
    "bad.md": b"\xff",
    "t.md": b"{{ nobody }}",
    "bad.schema.json": b"[",
    "good.schema.json": b'{"type": "object", "properties": {}, "additionalProperties": false}',
    "empty.jsonl": b"",
    "data.jsonl": lines({"id": "a", "input": {}}, {"id": "a", "input": {}}, {}),
}
"""Files of the package ``lab``, some with a defect that a rule reports."""


def _prompt(template: JsonValue, **variables: JsonValue) -> JsonObject:
    found = skill(template=template)
    spec = found["spec"]
    assert isinstance(spec, dict)
    implementation = spec["implementation"]
    assert isinstance(implementation, dict)
    if variables:
        implementation["variables"] = dict(variables)
    return found


def _world(loose: JsonValue, *, beside: bool) -> World:
    document = Document("out/x.yaml", Parsed(loose))
    if not beside:
        return World((document,), outside=frozenset({"out/x.yaml"}))
    contents = {"processgrid.yaml": dump_json(package()).encode(), **FILES}
    return World.from_packages({"lab": contents}, outside=[document])


@pytest.mark.parametrize(
    ("written", "code"),
    [
        (_prompt({"file": "AT/gone.md"}), "PGV019"),
        (_prompt({"file": "../../../gone.md"}), "PGV018"),
        (_prompt({"file": "AT/bad.md"}), "PGV020"),
        (_prompt({"file": "AT/t.md"}), "PGV088"),
        (_prompt("{{ nobody }}"), "PGV088"),
        (_prompt("None.", unused="${ input.vialId }"), "PGV089"),
        (skill(input_type={"$ref": "AT/bad.schema.json"}), "PGV006"),
        (suite(dataset={"file": "AT/empty.jsonl"}), "PGV107"),
        (suite(dataset={"file": "AT/data.jsonl"}), "PGV108"),
        (suite(dataset={"file": "AT/data.jsonl"}), "PGV109"),
    ],
)
def test_the_files_of_a_package_say_nothing_of_a_manifest_outside_it(
    written: JsonObject, code: str
) -> None:
    # AT stands for the directory of the package, from the directory of the manifest.
    text = dump_json(written)
    loose = read_yaml(text.replace("AT/", "../lab/").encode())
    assert isinstance(loose, Parsed)
    alone = validate(_world(loose.value, beside=False), SCHEMAS)
    assert validate(_world(loose.value, beside=True), SCHEMAS) == alone
    assert code not in {d.code for d in alone}
    # The same manifest inside the package is reported.
    contents = {
        "processgrid.yaml": dump_json(package()).encode(),
        "x.yaml": text.replace("AT/", "").encode(),
        **FILES,
    }
    inside = validate(World.from_packages({"lab": contents}), SCHEMAS)
    assert (code, "lab/x.yaml") in {(d.code, d.source) for d in inside}


@pytest.mark.parametrize("beside", [False, True])
@pytest.mark.parametrize("name", ["out/p.yaml", "out/processgrid.yaml", "lab/processgrid2.yaml"])
def test_a_package_manifest_outside_every_package_is_misplaced(name: str, beside: bool) -> None:
    document = Document(name, Parsed(package("loose")))
    contents = {"lab": {"processgrid.yaml": dump_json(package()).encode()}}
    world = (
        World.from_packages(contents, outside=[document])
        if beside
        else World((document,), outside=frozenset({name}))
    )
    assert where(validate(world, SCHEMAS)) == [("PGV065", name, "")]


def test_manifests_alone_are_not_told_where_a_package_manifest_lies() -> None:
    documents = (Document("p.yaml", Parsed(package("loose"))),)
    assert validate(World(documents), SCHEMAS) == []
    outside = (Document("e.yaml", Parsed(environment())),)
    assert validate(World(outside, outside=frozenset({"e.yaml"})), SCHEMAS) == []


def test_a_schema_file_is_not_read_for_a_manifest_outside_every_package() -> None:
    world = _world(skill(input_type={"$ref": "../lab/good.schema.json"}), beside=True)
    context, _ = accept(world, SCHEMAS)
    loose = next(m for m in context.manifests if m.source == "out/x.yaml")
    assert type_root(context, loose, "/spec/input") is None
    assert referred_files(context, loose) is None
