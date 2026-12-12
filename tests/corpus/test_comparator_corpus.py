"""The comparator against the comparator corpus: every entry's verdict is the comparator's.

The corpus (``comparator/*.yaml``) was written from the comparison rules of the specification
alone; see ``README.md``. It is read by the engine's own reader, so that numbers keep their exact
value. A disagreement is never resolved by editing an entry to agree: it is an engine defect (the
comparator is fixed), a corpus error (the entry is corrected and its ``reason`` says why) or a
specification defect (the entry stays, marked below as a known disagreement).
"""

from dataclasses import dataclass
from pathlib import Path

import pytest

from conformance_compare import compare
from processgrid.core.documents import JsonObject, JsonValue, Parsed, read_document

CORPUS_DIR = Path(__file__).resolve().parent / "comparator"

# Entries whose verdict the comparator does not give because the specification is at fault, by
# id, with the defect. Empty: no entry disagrees.
KNOWN_DISAGREEMENTS: dict[str, str] = {}


@dataclass(frozen=True)
class Entry:
    """One entry of the corpus, as JSON data."""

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


def read_entries(directory: Path) -> list[Entry]:
    """Return every entry of every corpus file, read by the engine's YAML reader."""
    entries: list[Entry] = []
    for path in sorted(directory.glob("*.yaml")):
        reading = read_document(path.read_bytes(), source=path.name)
        if not isinstance(reading, Parsed):
            raise ValueError(f"{path.name} is not readable: {reading.diagnostics}")
        items = _object(reading.value, path.name).get("entries")
        if not isinstance(items, list):
            raise TypeError(f"{path.name} has no list of entries")
        entries += [Entry(path.name, _object(item, path.name)) for item in items]
    return entries


ENTRIES = read_entries(CORPUS_DIR)


def test_the_corpus_has_entries() -> None:
    files = {entry.file for entry in ENTRIES}
    print(f"comparator corpus: {len(ENTRIES)} entries in {len(files)} files")
    assert len(ENTRIES) >= 60
    assert len({entry.id for entry in ENTRIES}) == len(ENTRIES)


def test_every_known_disagreement_names_an_entry() -> None:
    assert set(KNOWN_DISAGREEMENTS) <= {entry.id for entry in ENTRIES}


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(
            entry,
            id=entry.id,
            marks=[pytest.mark.xfail(reason=KNOWN_DISAGREEMENTS[entry.id], strict=True)]
            if entry.id in KNOWN_DISAGREEMENTS
            else [],
        )
        for entry in ENTRIES
    ],
)
def test_the_comparator_gives_the_entry_its_verdict(entry: Entry) -> None:
    data = entry.data
    given = _object(data.get("given", {}), "given")
    verdict = compare(
        str(data["type"]),
        given,
        _object(data["expected"], "expected"),
        _object(data["actual"], "actual"),
    )
    want = data["verdict"] == "pass"
    assert verdict.passed == want, f"{entry.file}: {entry.id}: {verdict.message}"
    # A failing verdict says where the output differs.
    assert verdict.passed or verdict.message
