"""The engine against the three independent corpora: assignability, schema diagnostics and CEL.

Each corpus (``assignability/``, ``schema/`` and ``cel/``, described in their ``README.md``) was
written from the specification's text alone. Every entry is read by the engine's own reader, so
that numbers keep their exact value, and run through the engine:

- an assignability pair is decided by ``assignable``; its verdict must be the entry's, with a
  reason beginning "not decided" where the entry says so, and a counterexample must be valid
  against the source and invalid against the target by the engine's schema validation;
- a manifest of the schema corpus is validated against the schema of its kind and, when that finds
  nothing, checked at its type positions; the diagnostics must be the entry's, by code and
  pointer, none more and none fewer, each with its ``expected`` where the entry gives one;
- an expression of the CEL corpus is checked against the schemas of its variables and, when the
  checker accepts it, evaluated with their values; a ``static-error`` must be reported by the
  checker, an ``evaluation-error`` by the evaluator, each with the entry's code among its
  diagnostics, and a value must equal the entry's with a type equivalent to it (each assignable to
  the other, as the conformance runner compares types).

A disagreement is never resolved by editing an entry to agree: it is an engine defect (the engine
is fixed), a corpus error or a specification defect. The last two are listed below by id, with the
text that decides them, as strict expected failures.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from conformance_compare import json_equal
from conformance_runner import types_equivalent
from processgrid import _spec
from processgrid.core.cel import Checked, Failed, check, evaluate
from processgrid.core.diagnostics import Absent
from processgrid.core.documents import JsonObject, JsonValue, Parsed, read_document
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import SchemaSet, check_types, validate_manifest
from processgrid.core.schema.verdict import Assignable, NotAssignable

CORPORA = Path(__file__).resolve().parent

EXPECTED_FAILURES: dict[str, str] = {}
"""Entries the engine disagrees with because the corpus or the specification is at fault, by id.

Empty: every disagreement found so far was an engine defect, and the engine was fixed.
"""

MINIMUM_ENTRIES = {"assignability": 60, "schema": 40, "cel": 150}
"""The fewest entries each corpus holds, by its own README; fewer means entries went missing."""


@dataclass(frozen=True)
class Entry:
    """One entry of a corpus, as JSON data."""

    corpus: str
    file: str
    data: JsonObject

    @property
    def id(self) -> str:
        """Return the id of the entry."""
        return str(self.data["id"])


def _object(value: JsonValue, where: str) -> JsonObject:
    if not isinstance(value, dict):
        raise TypeError(f"{where} is not an object")
    return value


def load(corpus: str) -> list[Entry]:
    """Return every entry of ``corpus``, read by the engine's reader, file by file."""
    entries: list[Entry] = []
    for path in sorted((CORPORA / corpus).glob("*.yaml")):
        reading = read_document(path.read_bytes(), source=path.name)
        if not isinstance(reading, Parsed):
            raise ValueError(f"{corpus}/{path.name} does not read: {reading.diagnostics}")
        listed = _object(reading.value, path.name).get("entries")
        if not isinstance(listed, list):
            raise TypeError(f"{corpus}/{path.name} has no list of entries")
        entries += [Entry(corpus, path.name, _object(item, path.name)) for item in listed]
    return entries


def params(corpus: str) -> list[object]:
    """Return the entries of ``corpus`` as test parameters, each listed failure marked strict."""
    return [
        pytest.param(
            entry,
            id=entry.id,
            marks=pytest.mark.xfail(strict=True, reason=EXPECTED_FAILURES[entry.id]),
        )
        if entry.id in EXPECTED_FAILURES
        else pytest.param(entry, id=entry.id)
        for entry in load(corpus)
    ]


@pytest.mark.parametrize("corpus", sorted(MINIMUM_ENTRIES))
def test_each_corpus_has_its_entries(corpus: str) -> None:
    entries = load(corpus)
    assert len(entries) >= MINIMUM_ENTRIES[corpus]
    assert len({entry.id for entry in entries}) == len(entries)


def test_every_expected_failure_names_an_entry_with_a_reason() -> None:
    ids = {entry.id for corpus in MINIMUM_ENTRIES for entry in load(corpus)}
    assert set(EXPECTED_FAILURES) <= ids
    assert all(reason.strip() for reason in EXPECTED_FAILURES.values())


# --- assignability -------------------------------------------------------------------------------


def _with_counterexample_schemas() -> SchemaSet:
    """Return the specification's schemas and each side of each pair with a counterexample.

    The side ``source`` of the pair ``id`` is at ``corpus/<id>/source.schema.json``, under an
    ``$id`` of its own, so that a reference ``#/$defs/<name>`` in it resolves in it.
    """
    files: dict[str, JsonValue] = {path: _spec.read(path) for path in _spec.files()}
    for entry in load("assignability"):
        if "counterexample" not in entry.data:
            continue
        for side in ("source", "target"):
            schema = _object(entry.data[side], f"{entry.id} {side}")
            path = f"corpus/{entry.id}/{side}.schema.json"
            files[path] = {**schema, "$id": f"https://example.test/{path}"}
    return SchemaSet(files)


@pytest.fixture(scope="module")
def counterexample_schemas() -> SchemaSet:
    return _with_counterexample_schemas()


@pytest.mark.parametrize("entry", params("assignability"))
def test_an_assignability_pair_has_its_verdict(
    entry: Entry, counterexample_schemas: SchemaSet
) -> None:
    data = entry.data
    verdict = assignable(Type(data["source"]), Type(data["target"]))
    if data["verdict"] == "assignable":
        assert isinstance(verdict, Assignable), verdict
        return
    assert isinstance(verdict, NotAssignable), verdict
    assert verdict.reason.startswith("not decided") is (data.get("notDecided") is True)
    if "counterexample" in data:
        value = data["counterexample"]
        at = f"corpus/{entry.id}"
        assert counterexample_schemas.validate(value, f"{at}/source.schema.json") == ()
        assert counterexample_schemas.validate(value, f"{at}/target.schema.json") != ()


# --- schema diagnostics --------------------------------------------------------------------------


def _key(diagnostic: JsonObject) -> tuple[str, str]:
    return str(diagnostic["code"]), str(diagnostic["pointer"])


@pytest.mark.parametrize("entry", params("schema"))
def test_a_manifest_has_its_diagnostics(entry: Entry) -> None:
    schemas = _spec.schema_set()
    manifest = entry.data["manifest"]
    found = validate_manifest(manifest, schemas=schemas) or check_types(manifest, schemas=schemas)
    reported = [diagnostic.to_json() for diagnostic in found]
    listed = entry.data["diagnostics"]
    assert isinstance(listed, list)
    expected = [_object(item, entry.id) for item in listed]
    assert sorted(_key(d) for d in reported) == sorted(_key(d) for d in expected)
    for want in (d for d in expected if "expected" in d):
        assert any(
            _key(got) == _key(want) and json_equal(got.get("expected"), want["expected"])
            for got in reported
        ), (want, reported)


# --- expressions ---------------------------------------------------------------------------------


def _variables(entry: Entry) -> Iterator[tuple[str, JsonObject]]:
    given = entry.data.get("variables", {})
    for name, variable in _object(given, entry.id).items():
        yield name, _object(variable, f"{entry.id} {name}")


@pytest.mark.parametrize("entry", params("cel"))
def test_an_expression_has_its_outcome(entry: Entry) -> None:
    types = {name: Type(variable["schema"]) for name, variable in _variables(entry)}
    expected = _object(entry.data["expected"], entry.id)
    checked = check(str(entry.data["expression"]), types, form="expression")
    if expected["outcome"] == "static-error":
        assert not isinstance(checked, Checked), checked.schema()
        assert expected["code"] in [d.code for d in checked.diagnostics], checked.diagnostics
        return
    assert isinstance(checked, Checked), checked.diagnostics
    values = {name: variable["value"] for name, variable in _variables(entry)}
    result = evaluate(checked, values)
    if expected["outcome"] == "evaluation-error":
        assert isinstance(result, Failed), result
        assert expected["code"] in [d.code for d in result.diagnostics], result.diagnostics
        return
    assert not isinstance(result, Failed | Absent), result
    assert json_equal(result, expected["value"]), result
    assert types_equivalent(checked.schema(), expected["type"]), checked.schema()
