"""Schema validation against the examples and schema cases of the pinned specification release.

The release archive is named by the environment variable ``PROCESSGRID_SPEC_ARCHIVE``; the tests
fail without it, as they fail on an archive of another version or one without examples. Every
invalid example must give exactly the code and pointer of each diagnostic its sidecar lists, and
every valid example none; every validation case about schemas must give the diagnostics it
expects, with the ``expected`` member where the case states one.
"""

import json
import os
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from processgrid import _spec
from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.documents import Parsed, read_document
from processgrid.core.schema.validation import SchemaSet, validate_manifest

ENVIRONMENT = "PROCESSGRID_SPEC_ARCHIVE"
INVALID_EXAMPLES = 356
"""The invalid examples of the pinned release (0.2.0): the test fails when it finds fewer."""

SIDECAR = ".expected.json"


@dataclass(frozen=True)
class Release:
    """The files of the release archive, by their path below its top directory."""

    files: dict[str, bytes]

    def below(self, folder: str) -> Iterator[tuple[str, bytes]]:
        for path in sorted(self.files):
            if path.startswith(folder):
                yield path, self.files[path]


def _archive() -> Path:
    named = os.environ.get(ENVIRONMENT)
    if not named:
        pytest.fail(f"{ENVIRONMENT} names no specification archive; set it to the pinned release")
    return Path(named)


@pytest.fixture(scope="module")
def release() -> Release:
    top = f"processgrid-spec-{_spec.spec_version()}/"
    files: dict[str, bytes] = {}
    with tarfile.open(_archive(), "r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name.startswith(top):
                extracted = archive.extractfile(member)
                assert extracted is not None
                files[member.name[len(top) :]] = extracted.read()
    if not files:
        pytest.fail(f"the archive holds no directory {top}: not the pinned release")
    return Release(files)


@pytest.fixture(scope="module")
def schemas() -> SchemaSet:
    return SchemaSet({path: _spec.read(path) for path in _spec.files()})


def _read(path: str, data: bytes) -> JsonValue:
    reading = read_document(data, "json" if path.endswith(".json") else "yaml", source=path)
    assert isinstance(reading, Parsed), f"{path} cannot be read: {reading}"
    return reading.value


def _index() -> dict[str, str]:
    index = _spec.read("schemas/index.json")
    assert isinstance(index, dict)
    return {name: str(path) for name, path in index.items()}


def test_every_invalid_example_gives_its_sidecar(release: Release, schemas: SchemaSet) -> None:
    index = _index()
    checked = 0
    wrong: list[str] = []
    for path, data in release.below("examples/invalid/"):
        if path.endswith(SIDECAR):
            continue
        name = path.split("/")[2]
        sidecar = json.loads(release.files[path + SIDECAR])
        want = {(entry["code"], entry["pointer"]) for entry in sidecar}
        found = {(d.code, d.pointer) for d in schemas.validate(_read(path, data), index[name])}
        checked += 1
        if found != want:
            wrong.append(f"{path}: found {sorted(found)}, the sidecar lists {sorted(want)}")
    print(f"invalid examples checked: {checked}")
    assert not wrong, "\n".join(wrong)
    assert checked >= INVALID_EXAMPLES, f"only {checked} invalid examples, {INVALID_EXAMPLES} known"


def test_every_valid_example_gives_no_diagnostic(release: Release, schemas: SchemaSet) -> None:
    index = _index()
    checked = 0
    wrong: list[str] = []
    for path, data in release.below("examples/valid/"):
        found = schemas.validate(_read(path, data), index[path.split("/")[2]])
        checked += 1
        if found:
            wrong.append(f"{path}: {[(d.code, d.pointer) for d in found]}")
    print(f"valid examples checked: {checked}")
    assert not wrong, "\n".join(wrong)
    assert checked > 0, "no valid example in the archive"


def test_every_case_about_schemas_gives_its_diagnostics(
    release: Release, schemas: SchemaSet
) -> None:
    checked = 0
    wrong: list[str] = []
    for path, data in release.below("conformance/cases/validation/"):
        case = _read(path, data)
        assert isinstance(case, dict)
        tags, given, expect = case.get("tags", []), case["given"], case["expect"]
        assert isinstance(tags, list)
        assert isinstance(given, dict)
        assert isinstance(expect, dict)
        manifests = given.get("manifests", {})
        if "schema" not in tags or set(given) != {"manifests"} or not isinstance(manifests, dict):
            continue
        listed = expect.get("diagnostics", [])
        assert isinstance(listed, list)
        if len(manifests) > 1 and listed:
            continue
        for source, manifest in manifests.items():
            found = validate_manifest(manifest, schemas=schemas, source=source)
            stated = {
                (str(entry["code"]), str(entry["pointer"])): entry.get("expected", ABSENT)
                for entry in listed
                if isinstance(entry, dict)
            }
            got = {(d.code, d.pointer): d.expected for d in found}
            checked += 1
            # The expected member is compared where the case states it, and only there.
            if got.keys() != stated.keys() or any(
                want is not ABSENT and got[pair] != want for pair, want in stated.items()
            ):
                wrong.append(f"{path}: found {got}, the case expects {stated}")
    print(f"manifests of schema cases checked: {checked}")
    assert not wrong, "\n".join(wrong)
    assert checked > 0, "no validation case about schemas in the archive"


def test_without_an_archive_the_tests_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENVIRONMENT, raising=False)
    with pytest.raises(pytest.fail.Exception, match=ENVIRONMENT):
        _archive()
