"""The engine against the static-rule corpus: every world validated, every verdict compared.

The corpus (``static/``, described in its ``README.md``) was written from the specification's text
alone. Every entry is read by the engine's own reader, so that numbers keep their exact value; its
``given`` is made a world exactly as the ``given`` of a validation case (``World.from_case``), with
the contexts it gives and no other, and validated by ``validate`` with every rule. The diagnostics
are compared with the entry's ``expect`` by the comparison of a validation case of the conformance
runner (``conformance_compare.compare``): the outcome, and every expected diagnostic by code,
pointer, source and severity, none more unless the entry allows additional diagnostics.

A disagreement is never resolved by editing an entry to agree: it is an engine defect (the engine
is fixed), a corpus error (the entry is corrected, and its ``reason`` says what was wrong) or a
specification defect. The last is listed below by id, with the text that decides it, as a strict
expected failure.
"""

from pathlib import Path

import pytest

from conformance_compare import compare
from processgrid import _spec
from processgrid.core.documents import JsonObject, JsonValue, Parsed, read_document
from processgrid.core.validator import World, validate

CORPUS = Path(__file__).resolve().parent / "static"

EXPECTED_FAILURES: dict[str, str] = {}
"""Entries the engine disagrees with because the specification is at fault, by id."""

MINIMUM_ENTRIES = 150
"""The fewest entries the corpus holds: 110 counterexamples and 40 near-misses, by its README."""

SCHEMAS = _spec.schema_set()


def _object(value: JsonValue, where: str) -> JsonObject:
    if not isinstance(value, dict):
        raise TypeError(f"{where} is not an object")
    return value


def load() -> list[JsonObject]:
    """Return every entry of the corpus, read by the engine's reader, file by file."""
    entries: list[JsonObject] = []
    files = sorted(CORPUS.glob("*.yaml"))
    if not files:
        raise ValueError(f"the corpus {CORPUS} holds no file")
    for path in files:
        reading = read_document(path.read_bytes(), source=path.name)
        if not isinstance(reading, Parsed):
            raise ValueError(f"static/{path.name} does not read: {reading.diagnostics}")
        listed = _object(reading.value, path.name).get("entries")
        if not isinstance(listed, list):
            raise TypeError(f"static/{path.name} has no list of entries")
        entries += [_object(item, path.name) for item in listed]
    return entries


def params() -> list[object]:
    """Return the entries as test parameters, each listed failure marked strict."""
    return [
        pytest.param(
            entry,
            id=str(entry["id"]),
            marks=pytest.mark.xfail(strict=True, reason=EXPECTED_FAILURES[str(entry["id"])]),
        )
        if entry["id"] in EXPECTED_FAILURES
        else pytest.param(entry, id=str(entry["id"]))
        for entry in load()
    ]


def test_the_corpus_has_its_entries() -> None:
    entries = load()
    print(f"static corpus: {len(entries)} entries, {len(EXPECTED_FAILURES)} expected failures")
    assert len(entries) >= MINIMUM_ENTRIES
    assert len({str(entry["id"]) for entry in entries}) == len(entries)


def test_every_expected_failure_names_an_entry_with_a_reason() -> None:
    ids = {str(entry["id"]) for entry in load()}
    assert set(EXPECTED_FAILURES) <= ids
    assert all(reason.strip() for reason in EXPECTED_FAILURES.values())


def output(given: JsonObject) -> JsonObject:
    """Return the engine's output for a world, in the shape of a validation case's output."""
    found = validate(World.from_case(given), SCHEMAS)
    errors = any(diagnostic.severity == "error" for diagnostic in found)
    return {
        "outcome": "invalid" if errors else "valid",
        "diagnostics": [diagnostic.to_json() for diagnostic in found],
    }


@pytest.mark.parametrize("entry", params())
def test_a_world_has_its_verdict(entry: JsonObject) -> None:
    given = _object(entry["given"], "given")
    actual = output(given)
    verdict = compare("validation", given, _object(entry["expect"], "expect"), actual)
    assert verdict.passed, verdict.message


def test_a_wrong_verdict_fails_the_comparison() -> None:
    entry = next(
        item for item in load() if _object(item["expect"], "expect")["outcome"] == "invalid"
    )
    given = _object(entry["given"], "given")
    wrong: JsonObject = {"outcome": "valid", "diagnostics": []}
    verdict = compare("validation", given, _object(entry["expect"], "expect"), wrong)
    assert not verdict.passed
