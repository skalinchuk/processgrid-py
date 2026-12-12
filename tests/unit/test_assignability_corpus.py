"""Checks of the assignability corpus in tests/corpus/assignability: its entries are well formed.

The corpus pairs a source schema with a target schema and states the verdict of the assignability
algorithm of the specification. These tests check the corpus itself and nothing else: they decide
no pair.
"""

import json
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest
import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

CORPUS_DIR = Path(__file__).resolve().parents[1] / "corpus" / "assignability"

ASSIGNABILITY = "profiles/assignability.md"
PROFILE = "profiles/json-schema-profile.md"
# The sections of the specification whose rules decide a verdict, as (file, heading).
SECTIONS = frozenset(
    {
        (ASSIGNABILITY, "Inputs and validity"),
        (ASSIGNABILITY, "The algorithm"),
        (ASSIGNABILITY, "Null and boolean"),
        (ASSIGNABILITY, "Numbers"),
        (ASSIGNABILITY, "Strings"),
        (ASSIGNABILITY, "Arrays"),
        (ASSIGNABILITY, "Objects"),
        (ASSIGNABILITY, "Patterns"),
        (ASSIGNABILITY, "Conservative cases"),
        (ASSIGNABILITY, "Limits"),
        (PROFILE, "Meaning"),
    }
)

VERDICTS = ("assignable", "not-assignable")
ID_PATTERN = re.compile(r"^assign(-[a-z0-9]+)+$")
# The keywords that make a pair one "with references, unions or patterns".
STRUCTURED_MEMBER = re.compile(r'(?<!\\)"(\$ref|anyOf|oneOf|pattern)": ')


@dataclass(frozen=True)
class Minimums:
    """The smallest totals the corpus must reach."""

    entries: int
    per_verdict: int
    structured: int


MINIMUMS = Minimums(entries=60, per_verdict=20, structured=10)
NO_MINIMUMS = Minimums(entries=0, per_verdict=0, structured=0)


class CorpusError(Exception):
    """The corpus is not well formed; the message names every cause."""


class Section(BaseModel):
    """The section of the specification that decides an entry."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    file: str
    heading: str


class Entry(BaseModel):
    """One entry: a pair of schemas and the verdict of the algorithm."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: str
    # Schemas are kept as plain objects: a schema nested hundreds of levels deep is in the corpus
    # on purpose, and is deeper than a JsonValue may be validated.
    source: object
    target: object
    verdict: Literal["assignable", "not-assignable"]
    counterexample: JsonValue = None
    conservative: bool = False
    not_decided: bool = Field(default=False, alias="notDecided")
    section: Section
    reason: str


class CorpusFile(BaseModel):
    """One file of the corpus: a list of entries."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    entries: list[Entry]


@dataclass(frozen=True)
class Counts:
    """What the check counted."""

    files: int
    entries: int
    by_verdict: dict[str, int]
    structured: int
    conservative: int

    def describe(self) -> str:
        """Return the counts as one line."""
        verdicts = ", ".join(f"{name} {self.by_verdict.get(name, 0)}" for name in VERDICTS)
        return (
            f"{self.files} files, {self.entries} entries ({verdicts}; "
            f"{self.structured} with references, unions or patterns; "
            f"{self.conservative} conservative)"
        )


def parse_file(name: str, text: str) -> list[Entry]:
    """Read one corpus file; raise CorpusError naming the file and the cause."""
    try:
        data: object = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise CorpusError(f"{name}: not readable as YAML: {error}") from error
    try:
        corpus = CorpusFile.model_validate(data)
    except ValidationError as error:
        causes = "; ".join(
            f"{'.'.join(str(part) for part in detail['loc']) or '<file>'}: {detail['msg']}"
            for detail in error.errors()
        )
        raise CorpusError(f"{name}: {causes}") from error
    if not corpus.entries:
        raise CorpusError(f"{name}: the file holds no entries")
    return corpus.entries


def is_structured(value: object) -> bool:
    """Whether a schema holds a reference, a union or a pattern anywhere."""
    # A member name in JSON text is a quoted string followed by a colon; a quotation mark inside a
    # string value is escaped, so the pattern finds member names only.
    return STRUCTURED_MEMBER.search(json.dumps(value)) is not None


def check_entry(entry: Entry) -> list[str]:
    """Return what is wrong with one entry, empty when nothing is."""
    problems: list[str] = []
    if not ID_PATTERN.match(entry.id):
        problems.append("id is not kebab-case beginning with `assign-`")
    if not isinstance(entry.source, dict):
        problems.append("`source` is not a schema object")
    if not isinstance(entry.target, dict):
        problems.append("`target` is not a schema object")
    if (entry.section.file, entry.section.heading) not in SECTIONS:
        problems.append(
            f"section {entry.section.file}: {entry.section.heading!r} is not a known section"
        )
    if not entry.reason.strip() or "\n" in entry.reason or not entry.reason.endswith("."):
        problems.append("reason is not one sentence on one line")
    has_counterexample = "counterexample" in entry.model_fields_set
    if entry.verdict == "assignable":
        if has_counterexample:
            problems.append("an assignable pair has a counterexample")
        if entry.conservative or entry.not_decided:
            problems.append("an assignable pair is marked conservative or not decided")
    elif has_counterexample == entry.conservative:
        problems.append(
            "a not-assignable pair needs exactly one of a counterexample and `conservative`"
        )
    return problems


def check_corpus(files: Sequence[tuple[str, str]], minimums: Minimums = MINIMUMS) -> Counts:
    """Check every file of the corpus and its totals; raise CorpusError naming every cause."""
    if not files:
        raise CorpusError("the corpus holds no files")
    problems: list[str] = []
    first_file: dict[str, str] = {}
    pairs: dict[str, str] = {}
    by_verdict: Counter[str] = Counter()
    structured = conservative = 0
    for name, text in files:
        for entry in parse_file(name, text):
            problems += [f"{name}: {entry.id}: {p}" for p in check_entry(entry)]
            if entry.id in first_file:
                problems.append(
                    f"{name}: {entry.id}: duplicate id, first in {first_file[entry.id]}"
                )
            first_file.setdefault(entry.id, name)
            pair = json.dumps([entry.source, entry.target], sort_keys=True)
            if pair in pairs:
                problems.append(f"{name}: {entry.id}: the same pair as {pairs[pair]}")
            pairs.setdefault(pair, entry.id)
            by_verdict[entry.verdict] += 1
            structured += is_structured(entry.source) or is_structured(entry.target)
            conservative += entry.conservative
    counts = Counts(len(files), by_verdict.total(), dict(by_verdict), structured, conservative)
    if counts.entries == 0:
        problems.append("the corpus holds no entries")
    if counts.entries < minimums.entries:
        problems.append(f"{counts.entries} entries, fewer than {minimums.entries}")
    problems += [
        f"{by_verdict[name]} {name} entries, fewer than {minimums.per_verdict}"
        for name in VERDICTS
        if by_verdict[name] < minimums.per_verdict
    ]
    if structured < minimums.structured:
        problems.append(
            f"{structured} entries with references, unions or patterns, "
            f"fewer than {minimums.structured}"
        )
    if problems:
        raise CorpusError(f"{counts.describe()}:\n" + "\n".join(problems))
    return counts


def read_corpus(directory: Path) -> list[tuple[str, str]]:
    """Return the name and text of every corpus file in the directory."""
    return [
        (path.name, path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*.yaml"))
    ]


def test_corpus_is_well_formed() -> None:
    counts = check_corpus(read_corpus(CORPUS_DIR))
    print(f"assignability corpus: {counts.describe()}")
    assert counts.entries >= MINIMUMS.entries


# --- Seeded violations: each must be rejected with a message that names its cause. ---------------


def _entry(entry_id: str = "assign-seed", verdict: str = "assignable") -> dict[str, object]:
    entry: dict[str, object] = {
        "id": entry_id,
        "source": {"type": "integer"},
        "target": {"type": "number"},
        "verdict": verdict,
        "section": {"file": ASSIGNABILITY, "heading": "Numbers"},
        "reason": "A seeded entry.",
    }
    if verdict == "not-assignable":
        entry["source"], entry["target"] = entry["target"], entry["source"]
        entry["counterexample"] = 0.5
    return entry


def _file(*entries: dict[str, object]) -> str:
    # JSON text is YAML text too, and json is typed where the YAML writer is not.
    return json.dumps({"entries": list(entries)}, indent=2)


def _check_one(entry: dict[str, object]) -> Counts:
    return check_corpus([("seed.yaml", _file(entry))], NO_MINIMUMS)


def test_seed_entries_are_accepted() -> None:
    assert _check_one(_entry()).entries == 1
    assert _check_one(_entry(verdict="not-assignable")).by_verdict == {"not-assignable": 1}


def test_null_counterexample_counts_as_present() -> None:
    entry = _entry(verdict="not-assignable")
    entry["counterexample"] = None
    assert _check_one(entry).entries == 1


def test_conservative_entry_without_counterexample_is_accepted() -> None:
    entry = _entry(verdict="not-assignable")
    del entry["counterexample"]
    entry["conservative"] = True
    entry["notDecided"] = True
    assert _check_one(entry).conservative == 1


@pytest.mark.parametrize("member", ["id", "source", "target", "verdict", "section", "reason"])
def test_missing_member_is_rejected(member: str) -> None:
    entry = _entry()
    del entry[member]
    with pytest.raises(CorpusError, match=rf"entries\.0\.{member}: Field required"):
        _check_one(entry)


def test_unknown_member_is_rejected() -> None:
    entry = _entry()
    entry["note"] = "not a member of the format"
    with pytest.raises(CorpusError, match=r"entries\.0\.note: Extra inputs are not permitted"):
        _check_one(entry)


@pytest.mark.parametrize("verdict", ["pass", "Assignable", "not assignable", ""])
def test_unknown_verdict_is_rejected(verdict: str) -> None:
    entry = _entry()
    entry["verdict"] = verdict
    with pytest.raises(CorpusError, match=r"entries\.0\.verdict: Input should be 'assignable'"):
        _check_one(entry)


def test_not_assignable_without_counterexample_is_rejected() -> None:
    entry = _entry(verdict="not-assignable")
    del entry["counterexample"]
    with pytest.raises(CorpusError, match=r"exactly one of a counterexample and `conservative`"):
        _check_one(entry)


def test_conservative_with_counterexample_is_rejected() -> None:
    entry = _entry(verdict="not-assignable")
    entry["conservative"] = True
    with pytest.raises(CorpusError, match=r"exactly one of a counterexample and `conservative`"):
        _check_one(entry)


def test_assignable_with_counterexample_is_rejected() -> None:
    entry = _entry()
    entry["counterexample"] = 1
    with pytest.raises(CorpusError, match=r"an assignable pair has a counterexample"):
        _check_one(entry)


@pytest.mark.parametrize("flag", ["conservative", "notDecided"])
def test_assignable_marked_conservative_is_rejected(flag: str) -> None:
    entry = _entry()
    entry[flag] = True
    with pytest.raises(CorpusError, match=r"marked conservative or not decided"):
        _check_one(entry)


@pytest.mark.parametrize("side", ["source", "target"])
def test_schema_that_is_not_an_object_is_rejected(side: str) -> None:
    entry = _entry()
    entry[side] = True
    with pytest.raises(CorpusError, match=rf"`{side}` is not a schema object"):
        _check_one(entry)


def test_unknown_section_is_rejected() -> None:
    entry = _entry()
    entry["section"] = {"file": ASSIGNABILITY, "heading": "Numbers and strings"}
    with pytest.raises(CorpusError, match=r"'Numbers and strings' is not a known section"):
        _check_one(entry)


def test_section_of_another_file_is_rejected() -> None:
    entry = _entry()
    entry["section"] = {"file": PROFILE, "heading": "Numbers"}
    with pytest.raises(CorpusError, match=r"json-schema-profile\.md: 'Numbers' is not a known"):
        _check_one(entry)


@pytest.mark.parametrize("entry_id", ["seed", "assign--seed", "Assign-seed", "schema-seed"])
def test_bad_id_is_rejected(entry_id: str) -> None:
    with pytest.raises(CorpusError, match=r"id is not kebab-case beginning with `assign-`"):
        _check_one(_entry(entry_id))


@pytest.mark.parametrize("reason", ["", "No full stop", "Two lines.\nOf reason."])
def test_reason_not_one_sentence_is_rejected(reason: str) -> None:
    entry = _entry()
    entry["reason"] = reason
    with pytest.raises(CorpusError, match=r"reason is not one sentence on one line"):
        _check_one(entry)


def test_duplicate_id_is_rejected() -> None:
    other = _entry(verdict="not-assignable")
    files = [("a.yaml", _file(_entry())), ("b.yaml", _file(other))]
    with pytest.raises(CorpusError, match=r"b\.yaml: assign-seed: duplicate id, first in a\.yaml"):
        check_corpus(files, NO_MINIMUMS)


def test_duplicate_pair_is_rejected() -> None:
    files = [("seed.yaml", _file(_entry(), _entry("assign-again")))]
    with pytest.raises(CorpusError, match=r"assign-again: the same pair as assign-seed"):
        check_corpus(files, NO_MINIMUMS)


def test_counts_below_minimums_are_rejected() -> None:
    with pytest.raises(CorpusError) as caught:
        check_corpus([("seed.yaml", _file(_entry()))], MINIMUMS)
    message = str(caught.value)
    assert "1 entries, fewer than 60" in message
    assert "0 not-assignable entries, fewer than 20" in message
    assert "0 entries with references, unions or patterns, fewer than 10" in message


def test_structured_pairs_are_counted() -> None:
    entry = _entry()
    entry["target"] = {"anyOf": [{"type": "number"}, {"type": "null"}]}
    assert _check_one(entry).structured == 1
    assert is_structured({"items": {"type": "string", "pattern": "^a$"}})
    assert not is_structured({"type": "string", "maxLength": 3})
    assert not is_structured({"enum": ["pattern", 'say "anyOf": no']})


def test_empty_corpus_and_empty_file_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"the corpus holds no files"):
        check_corpus([], NO_MINIMUMS)
    with pytest.raises(CorpusError, match=r"seed\.yaml: the file holds no entries"):
        check_corpus([("seed.yaml", _file())], NO_MINIMUMS)


def test_unreadable_file_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"seed\.yaml: not readable as YAML"):
        check_corpus([("seed.yaml", "entries: [")], NO_MINIMUMS)
