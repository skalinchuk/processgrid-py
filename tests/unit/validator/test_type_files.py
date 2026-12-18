"""Types kept in schema files are types: moving them there changes no verdict.

Every world of the static corpus and every validation case of the specification is validated as it
is written and again with each of its types moved into files: the type into a file of its own, and
its definitions into another file that the first refers to. The diagnostics are the same, by code,
source and pointer, but for those of the digests, which cover the bytes of the files.

A type that the profile rejects, or that is not an object, stays where it is. A diagnostic inside a
type is placed at the type position, on both sides: in a file, it is reported at the reference.
"""

import re
from pathlib import Path

import pytest
from tests.unit.release import unpack
from tests.unit.validator.worlds import SCHEMAS

from processgrid.cli.report import dump_json
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import child, split
from processgrid.core.documents import Parsed, read_document
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import TYPE_REFERENCE
from processgrid.core.validator import World, validate
from processgrid.core.validator.composition import rewrite

DIGESTS = frozenset({"PGV058", "PGV059", "PGV074", "PGV075"})
"""The rules of digests and of what they cover, which change with the bytes of the files."""


def _usable(schema: JsonValue) -> bool:
    if not isinstance(schema, dict) or SCHEMAS.validate(schema, TYPE_REFERENCE):
        return False
    return not check_profile(Type(schema))


def _positions(value: JsonValue) -> tuple[str, ...]:
    try:
        return SCHEMAS.type_positions(value, SCHEMAS.schema_of(value))
    except (KeyError, LookupError, TypeError, ValueError):
        return ()


def _moved(schema: JsonObject, name: str) -> dict[str, JsonValue]:
    """Return the files that hold ``schema``: itself, and its definitions apart."""
    definitions = schema.get("$defs")
    if not isinstance(definitions, dict) or not definitions:
        return {f"{name}.schema.json": schema}
    apart = f"{name}-defs.schema.json"

    def outward(reference: str) -> str:
        return apart + reference if reference.startswith("#/$defs/") else reference

    # In their own file the definitions refer to each other as they did.
    return {f"{name}.schema.json": rewrite(schema, outward), apart: {"$defs": definitions}}


def _object(value: JsonValue) -> JsonObject:
    assert isinstance(value, dict)
    return value


def filed(given: JsonObject) -> tuple[JsonObject, dict[str, list[str]]]:
    """Return ``given`` with its types in files, and the pointers of the types moved, by source."""
    manifests = dict(_object(given["manifests"]))
    files = dict(_object(given.get("files") or {}))
    moved: dict[str, list[str]] = {}
    for source, written in list(manifests.items()):
        directory, _, base = source.rpartition("/")
        # A schema file has a name of lower-case letters, digits and hyphens.
        stem = re.sub("[^a-z0-9-]", "-", base.rpartition(".")[0].lower())
        value = written
        for index, pointer in enumerate(_positions(written)):
            schema = Type(written, pointer).schema
            if not isinstance(schema, dict) or not _usable(schema):
                continue
            name = f"t-{stem}-{index}"
            for path, content in _moved(schema, name).items():
                files[f"{directory}/{path}" if directory else path] = dump_json(content)
            value = _replaced(value, pointer, {"$ref": f"{name}.schema.json"})
            moved.setdefault(source, []).append(pointer)
        manifests[source] = value
    return {**given, "manifests": manifests, "files": files}, moved


def _replaced(value: JsonValue, pointer: str, new: JsonValue) -> JsonValue:
    """Return a copy of ``value`` with ``new`` at ``pointer``, below members of objects only."""
    tokens = split(pointer)
    if not tokens:
        return new
    found = _object(value)
    rest = "".join(child("", token) for token in tokens[1:])
    return {**found, tokens[0]: _replaced(found[tokens[0]], rest, new)}


def verdict(given: JsonObject, moved: dict[str, list[str]]) -> list[tuple[str, str, str]]:
    """Return the diagnostics of ``given``, each pointer in a moved type put at the type."""
    found = validate(World.from_case(given), SCHEMAS)
    placed: set[tuple[str, str, str]] = set()
    for diagnostic in found:
        if diagnostic.code in DIGESTS:
            continue
        pointer = diagnostic.pointer
        for position in moved.get(str(diagnostic.source), ()):
            if pointer.startswith(position + "/"):
                pointer = position
        placed.add((diagnostic.code, str(diagnostic.source), pointer))
    return sorted(placed)


CORPUS = Path(__file__).resolve().parents[2] / "corpus" / "static"


def _cases() -> list[object]:
    """Return the world of every entry of the static corpus, by the id of the entry."""
    found: list[object] = []
    for path in sorted(CORPUS.glob("*.yaml")):
        reading = read_document(path.read_bytes(), source=path.name)
        assert isinstance(reading, Parsed)
        entries = _object(reading.value)["entries"]
        assert isinstance(entries, list)
        found += [pytest.param(_object(e)["given"], id=str(_object(e)["id"])) for e in entries]
    assert len(found) > 100
    return found


def _with_files(given: JsonValue) -> JsonObject:
    """Return ``given`` with files, so that both sides have the files of the packages."""
    found = _object(given)
    return {**found, "files": found.get("files") or {}}


@pytest.mark.parametrize("given", _cases())
def test_a_world_of_the_corpus_keeps_its_verdict(given: JsonObject) -> None:
    written = _with_files(given)
    moved_world, moved = filed(written)
    assert verdict(moved_world, moved) == verdict(written, moved)


def test_every_validation_case_of_the_specification_keeps_its_verdict(tmp_path: Path) -> None:
    cases = unpack("conformance/cases/validation", tmp_path)
    count = 0
    differing: list[str] = []
    for path in sorted(cases.glob("*.yaml")):
        reading = read_document(path.read_bytes(), source=path.name)
        assert isinstance(reading, Parsed)
        case = reading.value
        assert isinstance(case, dict)
        written = _with_files(case["given"])
        moved_world, moved = filed(written)
        if moved:
            count += 1
            if verdict(moved_world, moved) != verdict(written, moved):
                differing.append(path.name)
    assert count > 100
    assert differing == []
