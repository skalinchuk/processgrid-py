"""Digests of manifests, files and packages, as the specification's chapter on versions says.

The manifests and files of the chapter's worked examples are copied here as they are written
there, and their digests recomputed.
"""

import decimal
import hashlib
from decimal import Decimal
from pathlib import Path

import pytest

from processgrid.core.canonical import Canonical, NotCanonical, canonical
from processgrid.core.digests import (
    DESCRIPTOR,
    LOCKFILE,
    PREFIX,
    digest_document,
    file_digest,
    manifest_digest,
    package_digest,
    package_files,
    value_digest,
)
from processgrid.core.documents import JsonValue, Parsed, read_yaml

RELEASED = Path(__file__).parent / "released"

EXAMPLE_1 = """\
apiVersion: processgrid/v1alpha1
kind: Process
metadata:
  name: check-sample-mass
  version: 1.0.0
  labels:
    bench: b-12
spec:
  # The smallest mass the balance can weigh is part of the type.
  input:
    type: object
    properties:
      grams:
        type: number
        minimum: 0.50
    required: [grams]
    additionalProperties: false
  output:
    type: object
    properties:
      enough:
        type: boolean
    required: [enough]
    additionalProperties: false
  start: decide
  steps:
    decide:
      kind: end
      output:
        enough: ${ input.grams >= 2.5 }
"""

EXAMPLE_1_CANONICAL = (
    '{"files":{},"manifest":{"apiVersion":"processgrid/v1alpha1","kind":"Process","metadata":'
    '{"labels":{"bench":"b-12"},"name":"check-sample-mass","version":"1.0.0"},"spec":{"input":'
    '{"additionalProperties":false,"properties":{"grams":{"minimum":0.5,"type":"number"}},'
    '"required":["grams"],"type":"object"},"output":{"additionalProperties":false,"properties":'
    '{"enough":{"type":"boolean"}},"required":["enough"],"type":"object"},"start":"decide",'
    '"steps":{"decide":{"kind":"end","output":{"enough":"${ input.grams >= 2.5 }"}}}}}}'
)

EXAMPLE_1_DIGEST = "sha256:c5f59dff87d0b65a1a720f1e63c0aafb2dfcd56bd84120fac0cb177368e0c5a0"

EXAMPLE_2 = (
    "apiVersion: processgrid/v1alpha1\n"
    "kind: Process\n"
    "metadata:\n"
    "  version: 1.1.0\n"
    "  name: check-sample-mass\n"
    "spec:\n"
    "  start: decide\n"
    "  input: {type: object, properties: {grams: {type: number, minimum: 5e-1}},"
    " required: [grams], additionalProperties: false}\n"
    "  output:\n"
    "    $ref: types/verdict.schema.json\n"
    "  steps:\n"
    "    decide:\n"
    "      kind: end\n"
    "      output:\n"
    "        enough: ${ input.grams >= 2.5 }\n"
)

VERDICT_SCHEMA = b"""\
{
  "type": "object",
  "properties": {
    "enough": {
      "type": "boolean"
    }
  },
  "required": [
    "enough"
  ],
  "additionalProperties": false
}
"""

VERDICT_DIGEST = "sha256:f8c9add6525717280de3b0d43cf7f3e02eb4d9c8799b55231ef8ac0a05e6b596"

EXAMPLE_2_CANONICAL = (
    '{"files":{"types/verdict.schema.json":"sha256:f8c9add6525717280de3b0d43cf7f3e02eb4d9c8799b5'
    '5231ef8ac0a05e6b596"},"manifest":{"apiVersion":"processgrid/v1alpha1","kind":"Process",'
    '"metadata":{"name":"check-sample-mass","version":"1.1.0"},"spec":{"input":'
    '{"additionalProperties":false,"properties":{"grams":{"minimum":0.5,"type":"number"}},'
    '"required":["grams"],"type":"object"},"output":{"$ref":"types/verdict.schema.json"},'
    '"start":"decide","steps":{"decide":{"kind":"end","output":{"enough":'
    '"${ input.grams >= 2.5 }"}}}}}}'
)

EXAMPLE_2_DIGEST = "sha256:758e9e62ef4d16ed8c4e4986b6c8c20f257815a274626fcac9654b64014c615f"

EXAMPLE_3 = """\
apiVersion: processgrid/v1alpha1
kind: Skill
metadata:
  name: tare-balance
  version: 1.0.0
spec:
  description: Tares the bench balance before a sample is weighed.
  output:
    type: boolean
  effects:
    - lab-instruments/balance.write
  implementation:
    kind: code
    runtime: python
    function: tare
    source:
      file: ../src/bench/tare.py
      include:
        - file: ../src/bench/units.py
"""

TARE_PY = b"""\
from bench.units import GRAM


def tare(balance):
    return balance.zero(unit=GRAM)
"""

UNITS_PY = b"""\
GRAM = "g"
"""

EXAMPLE_3_CANONICAL = (
    '{"files":{"../src/bench/tare.py":"sha256:17634ad2860a4a0d35388ffa54e59d97eda9b4c76842452f4b9'
    '49ad3352e6362","../src/bench/units.py":"sha256:05214af722108c6a9c3db6ee435cdde3182a6c2aa865'
    'be86a3b5c6694db8bc43"},"manifest":{"apiVersion":"processgrid/v1alpha1","kind":"Skill",'
    '"metadata":{"name":"tare-balance","version":"1.0.0"},"spec":{"description":"Tares the bench'
    ' balance before a sample is weighed.","effects":["lab-instruments/balance.write"],'
    '"implementation":{"function":"tare","kind":"code","runtime":"python","source":{"file":'
    '"../src/bench/tare.py","include":[{"file":"../src/bench/units.py"}]}},"output":{"type":'
    '"boolean"}}}}'
)

EXAMPLE_3_DIGEST = "sha256:993ab581b2a384bec89f7af32fcc5e3b444958713cb5375f6286eb03100f245a"


def read(text: str) -> JsonValue:
    reading = read_yaml(text.encode())
    assert isinstance(reading, Parsed), reading
    return reading.value


def canonical_text(value: JsonValue) -> str:
    form = canonical(value)
    assert isinstance(form, Canonical), form
    return form.data.decode("utf-8")


def test_worked_example_1_a_manifest_without_files() -> None:
    manifest = read(EXAMPLE_1)
    assert canonical_text(digest_document(manifest, {})) == EXAMPLE_1_CANONICAL
    assert manifest_digest(manifest) == EXAMPLE_1_DIGEST
    assert manifest_digest(manifest, {}) == EXAMPLE_1_DIGEST


def test_worked_example_1_removing_the_label_gives_another_digest() -> None:
    manifest = read(EXAMPLE_1.replace("  labels:\n    bench: b-12\n", ""))
    digest = manifest_digest(manifest)
    assert isinstance(digest, str)
    assert digest != EXAMPLE_1_DIGEST


def test_worked_example_1_written_otherwise_gives_the_same_digest() -> None:
    reordered = (
        '{"spec": {"steps": {"decide": {"output": {"enough": "${ input.grams >= 2.5 }"},'
        ' "kind": "end"}}, "start": "decide", "output": {"type": "object", "required": ["enough"],'
        ' "properties": {"enough": {"type": "boolean"}}, "additionalProperties": false},'
        ' "input": {"required": ["grams"], "type": "object", "additionalProperties": false,'
        ' "properties": {"grams": {"type": "number", "minimum": 5.0e-1}}}},'
        ' "metadata": {"version": "1.0.0", "name": "check-sample-mass",'
        ' "labels": {"bench": "b-12"}}, "kind": "Process", "apiVersion": "processgrid/v1alpha1"}'
    )
    assert manifest_digest(read(reordered)) == EXAMPLE_1_DIGEST


def test_worked_example_2_a_manifest_with_a_type_in_a_file() -> None:
    manifest = read(EXAMPLE_2)
    files = {"types/verdict.schema.json": VERDICT_SCHEMA}
    assert file_digest(VERDICT_SCHEMA) == VERDICT_DIGEST
    assert canonical_text(digest_document(manifest, files)) == EXAMPLE_2_CANONICAL
    assert manifest_digest(manifest, files) == EXAMPLE_2_DIGEST


def test_worked_example_2_reindenting_the_schema_file_changes_the_digest() -> None:
    manifest = read(EXAMPLE_2)
    files = {"types/verdict.schema.json": VERDICT_SCHEMA.replace(b"  ", b"    ")}
    digest = manifest_digest(manifest, files)
    assert isinstance(digest, str)
    assert digest != EXAMPLE_2_DIGEST


def test_worked_example_3_a_code_skill_with_files() -> None:
    manifest = read(EXAMPLE_3)
    files = {"../src/bench/tare.py": TARE_PY, "../src/bench/units.py": UNITS_PY}
    assert canonical_text(digest_document(manifest, files)) == EXAMPLE_3_CANONICAL
    assert manifest_digest(manifest, files) == EXAMPLE_3_DIGEST


@pytest.mark.parametrize(
    "context",
    [
        decimal.Context(prec=1),
        decimal.Context(prec=2, rounding=decimal.ROUND_UP),
        decimal.Context(traps=[decimal.Inexact, decimal.Rounded]),
    ],
    ids=["prec-1", "prec-2-up", "traps"],
)
def test_the_worked_examples_do_not_depend_on_the_decimal_context(
    context: decimal.Context,
) -> None:
    examples: list[tuple[JsonValue, dict[str, bytes], str]] = [
        (read(EXAMPLE_1), {}, EXAMPLE_1_DIGEST),
        (read(EXAMPLE_2), {"types/verdict.schema.json": VERDICT_SCHEMA}, EXAMPLE_2_DIGEST),
        (
            read(EXAMPLE_3),
            {"../src/bench/tare.py": TARE_PY, "../src/bench/units.py": UNITS_PY},
            EXAMPLE_3_DIGEST,
        ),
    ]
    with decimal.localcontext(context):
        for manifest, files, digest in examples:
            assert manifest_digest(manifest, files) == digest


def test_worked_example_3_changing_the_code_changes_the_digest() -> None:
    manifest = read(EXAMPLE_3)
    files = {"../src/bench/tare.py": TARE_PY, "../src/bench/units.py": b'GRAM = "kg"\n'}
    assert manifest_digest(manifest, files) != EXAMPLE_3_DIGEST


def test_a_file_digest_is_of_the_exact_bytes() -> None:
    assert file_digest(b"") == (
        "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
    assert file_digest(b"a\n") != file_digest(b"a\r\n")
    assert file_digest(b"a\n") != file_digest(b"a\n\n")
    assert file_digest(b"\xff") == PREFIX + hashlib.sha256(b"\xff").hexdigest()
    assert PREFIX == "sha256:"


def test_the_digest_of_a_json_value() -> None:
    assert value_digest({"b": 1, "a": [True, None]}) == (
        PREFIX + hashlib.sha256(b'{"a":[true,null],"b":1}').hexdigest()
    )
    assert value_digest(None) == PREFIX + hashlib.sha256(b"null").hexdigest()


def test_a_manifest_with_a_number_that_does_not_survive_has_no_digest() -> None:
    manifest = read("spec:\n  input:\n    maximum: 9007199254740993\n")
    digest = manifest_digest(manifest, source="skills/measure-ph.yaml")
    assert isinstance(digest, NotCanonical)
    # The pointer is into the manifest, not into the digest document around it.
    assert [(d.code, d.pointer, d.source) for d in digest.diagnostics] == [
        ("PGV058", "/spec/input/maximum", "skills/measure-ph.yaml")
    ]
    assert isinstance(value_digest(9007199254740993), NotCanonical)


def test_the_released_case_of_a_number_not_exact_points_into_its_manifest() -> None:
    source = "skills/measure-ph.yaml"
    case = "validation-version-number-not-exact-in-canonical-json"
    reading = read_yaml((RELEASED / case / source).read_bytes(), source=source)
    assert isinstance(reading, Parsed)
    digest = manifest_digest(reading.value, source=source)
    assert isinstance(digest, NotCanonical)
    assert [(d.code, d.source, d.pointer) for d in digest.diagnostics] == [
        ("PGV058", source, "/spec/input/properties/count/maximum")
    ]


@pytest.mark.parametrize(
    ("manifest", "pointers"),
    [
        (9007199254740993, [""]),
        ([9007199254740993, 1, Decimal("1e400")], ["/0", "/2"]),
        ({"manifest": {"files": 9007199254740993}}, ["/manifest/files"]),
    ],
    ids=["root", "items", "envelope-names"],
)
def test_a_diagnostic_of_a_manifest_digest_points_into_the_manifest(
    manifest: JsonValue, pointers: list[str]
) -> None:
    files = {"a.txt": b"a"}
    for digest in (manifest_digest(manifest, files), package_digest(manifest, files)):
        assert isinstance(digest, NotCanonical)
        assert [d.pointer for d in digest.diagnostics] == pointers


@pytest.mark.parametrize(
    ("paths", "kept"),
    [
        (
            [
                DESCRIPTOR,
                LOCKFILE,
                "skills/weigh.yaml",
                "prompts/a.md",
                ".git/config",
                "types/.hidden.json",
                "a/.b/c.txt",
                "skills/processgrid.yaml",
                "README.md",
            ],
            ["README.md", "prompts/a.md", "skills/processgrid.yaml", "skills/weigh.yaml"],
        ),
        ([], []),
        ([DESCRIPTOR, LOCKFILE, ".gitignore"], []),
        (["z", "a", "m/n"], ["a", "m/n", "z"]),
    ],
)
def test_the_files_of_a_package(paths: list[str], kept: list[str]) -> None:
    assert package_files(paths) == kept


@pytest.mark.parametrize("path", ["", "/abs", "a//b", "a/", "a\\b"])
def test_a_path_that_is_not_relative_is_a_defect(path: str) -> None:
    with pytest.raises(ValueError, match="not a relative path"):
        package_files([path])


def test_a_package_digest_names_its_source_in_its_diagnostics() -> None:
    descriptor = read("spec:\n  limit: 9007199254740993\n")
    digest = package_digest(descriptor, {"a.txt": b"a"}, source="processgrid.yaml")
    assert isinstance(digest, NotCanonical)
    assert [(d.pointer, d.source) for d in digest.diagnostics] == [
        ("/spec/limit", "processgrid.yaml")
    ]
    unnamed = package_digest(descriptor, {})
    assert isinstance(unnamed, NotCanonical)
    assert unnamed.diagnostics[0].source is None


def test_the_digest_of_a_package() -> None:
    descriptor = read("apiVersion: processgrid/v1alpha1\nkind: Package\nmetadata:\n  name: p\n")
    files = {
        DESCRIPTOR: b"ignored: the descriptor is the manifest\n",
        LOCKFILE: b"ignored too\n",
        ".git/HEAD": b"ignored\n",
        "skills/a.yaml": b"a\n",
        "types/t.schema.json": b"{}\n",
    }
    expected = manifest_digest(
        descriptor, {"skills/a.yaml": b"a\n", "types/t.schema.json": b"{}\n"}
    )
    assert package_digest(descriptor, files) == expected
    changed = {**files, "skills/a.yaml": b"b\n"}
    assert package_digest(descriptor, changed) != expected
    ignored = {**files, ".git/HEAD": b"other\n", LOCKFILE: b"other\n"}
    assert package_digest(descriptor, ignored) == expected
    assert package_digest(descriptor, {}) == manifest_digest(descriptor)
