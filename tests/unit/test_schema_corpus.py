"""Checks of the schema diagnostics corpus in tests/corpus/schema: its entries are well formed.

The corpus pairs an invalid manifest with the diagnostics that the specification fixes for it.
These tests check the corpus itself and nothing else: they validate no manifest.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

CORPUS_DIR = Path(__file__).resolve().parents[1] / "corpus" / "schema"

# The sections of the specification that fix a code and a location, as (file, heading).
SECTIONS = frozenset(
    {
        ("docs/conventions.md", "Fields"),
        ("docs/diagnostics.md", "The diagnostic of an unmatched union"),
        ("docs/validation.md", "Reading and schema validity"),
        ("profiles/README.md", "Profiles"),
    }
)

# The codes an entry may expect: those of schema-diagnostics.json, and the rules of the type
# profile that its meta-schema cannot express and that need no file of a package.
SCHEMA_CODES = frozenset({f"PGS{number:03d}" for number in range(1, 22)} | {"PGS099"})
PROFILE_RULE_CODES = frozenset({"PGV004", "PGV005", "PGV008", "PGV009", "PGV010", "PGV011"})
CODES = SCHEMA_CODES | PROFILE_RULE_CODES
# The one code of the area S whose `expected` the specification fixes.
CODES_WITH_EXPECTED = frozenset({"PGS019"})
ID_PATTERN = re.compile(r"^schema(-[a-z0-9]+)+$")
POINTER_PATTERN = re.compile(r"^(/([^/~]|~[01])*)*$")
MIN_ENTRIES = 40


class CorpusError(Exception):
    """The corpus is not well formed; the message names every cause."""


class Section(BaseModel):
    """The section of the specification that decides an entry."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    file: str
    heading: str


class Diagnostic(BaseModel):
    """An expected diagnostic: its code, its pointer and, where fixed, its `expected`."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    code: str
    pointer: str
    expected: JsonValue = None


class Entry(BaseModel):
    """One entry: an invalid manifest and every diagnostic it produces."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: str
    manifest: dict[str, JsonValue]
    diagnostics: list[Diagnostic]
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
    diagnostics: int

    def describe(self) -> str:
        """Return the counts as one line."""
        return f"{self.files} files, {self.entries} entries, {self.diagnostics} diagnostics"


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


def resolves(document: JsonValue, pointer: str) -> bool:
    """Whether a JSON pointer addresses a value of the document."""
    value = document
    for token in pointer.split("/")[1:]:
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            if int(key) >= len(value):
                return False
            value = value[int(key)]
        else:
            return False
    return True


def check_diagnostic(diagnostic: Diagnostic, manifest: dict[str, JsonValue]) -> list[str]:
    """Return what is wrong with one expected diagnostic."""
    problems: list[str] = []
    if diagnostic.code not in CODES:
        problems.append(f"code {diagnostic.code!r} is not one the corpus may expect")
    if not POINTER_PATTERN.fullmatch(diagnostic.pointer):
        problems.append(f"pointer {diagnostic.pointer!r} is not a JSON pointer")
    elif not resolves(manifest, diagnostic.pointer):
        problems.append(f"pointer {diagnostic.pointer!r} addresses no value of the manifest")
    if "expected" in diagnostic.model_fields_set and diagnostic.code not in CODES_WITH_EXPECTED:
        problems.append(f"{diagnostic.code} has no `expected` that the specification fixes")
    return problems


def check_entry(entry: Entry) -> list[str]:
    """Return what is wrong with one entry, empty when nothing is."""
    problems: list[str] = []
    if not ID_PATTERN.match(entry.id):
        problems.append("id is not kebab-case beginning with `schema-`")
    if (entry.section.file, entry.section.heading) not in SECTIONS:
        problems.append(
            f"section {entry.section.file}: {entry.section.heading!r} is not a known section"
        )
    if not entry.reason.strip() or "\n" in entry.reason or not entry.reason.endswith("."):
        problems.append("reason is not one sentence on one line")
    if not entry.diagnostics:
        problems.append("an invalid manifest needs at least one diagnostic")
    places = [(d.code, d.pointer) for d in entry.diagnostics]
    if len(set(places)) != len(places):
        problems.append("two expected diagnostics share code and pointer")
    for diagnostic in entry.diagnostics:
        problems += check_diagnostic(diagnostic, entry.manifest)
    return problems


def check_corpus(files: Sequence[tuple[str, str]], minimum: int = MIN_ENTRIES) -> Counts:
    """Check every file of the corpus and its totals; raise CorpusError naming every cause."""
    if not files:
        raise CorpusError("the corpus holds no files")
    problems: list[str] = []
    first_file: dict[str, str] = {}
    entries = diagnostics = 0
    for name, text in files:
        for entry in parse_file(name, text):
            problems += [f"{name}: {entry.id}: {p}" for p in check_entry(entry)]
            if entry.id in first_file:
                problems.append(
                    f"{name}: {entry.id}: duplicate id, first in {first_file[entry.id]}"
                )
            first_file.setdefault(entry.id, name)
            entries += 1
            diagnostics += len(entry.diagnostics)
    counts = Counts(len(files), entries, diagnostics)
    if entries == 0:
        problems.append("the corpus holds no entries")
    if entries < minimum:
        problems.append(f"{entries} entries, fewer than {minimum}")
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
    print(f"schema corpus: {counts.describe()}")
    assert counts.entries >= MIN_ENTRIES


# --- Seeded violations: each must be rejected with a message that names its cause. ---------------


def _entry(entry_id: str = "schema-seed") -> dict[str, object]:
    return {
        "id": entry_id,
        "manifest": {"kind": "Process", "spec": {"steps": [{"kind": "end"}]}},
        "diagnostics": [{"code": "PGS001", "pointer": "/spec/steps/0"}],
        "section": {"file": "docs/conventions.md", "heading": "Fields"},
        "reason": "A seeded entry.",
    }


def _file(*entries: dict[str, object]) -> str:
    # JSON text is YAML text too, and json is typed where the YAML writer is not.
    return json.dumps({"entries": list(entries)}, indent=2)


def _check_one(entry: dict[str, object]) -> Counts:
    return check_corpus([("seed.yaml", _file(entry))], 0)


def _with_diagnostic(**diagnostic: str) -> dict[str, object]:
    entry = _entry()
    entry["diagnostics"] = [diagnostic]
    return entry


def test_seed_entry_is_accepted() -> None:
    assert _check_one(_entry()).diagnostics == 1


def test_union_diagnostic_with_expected_is_accepted() -> None:
    entry = _with_diagnostic(code="PGS019", pointer="/spec", expected="kind: one of a, b")
    assert _check_one(entry).entries == 1


@pytest.mark.parametrize("member", ["id", "manifest", "diagnostics", "section", "reason"])
def test_missing_member_is_rejected(member: str) -> None:
    entry = _entry()
    del entry[member]
    with pytest.raises(CorpusError, match=rf"entries\.0\.{member}: Field required"):
        _check_one(entry)


def test_unknown_member_is_rejected() -> None:
    entry = _entry()
    entry["outcome"] = "invalid"
    with pytest.raises(CorpusError, match=r"entries\.0\.outcome: Extra inputs are not permitted"):
        _check_one(entry)


def test_diagnostic_without_pointer_is_rejected() -> None:
    entry = _entry()
    entry["diagnostics"] = [{"code": "PGS001"}]
    with pytest.raises(CorpusError, match=r"diagnostics\.0\.pointer: Field required"):
        _check_one(entry)


@pytest.mark.parametrize("code", ["PGS022", "PGV006", "PGX201", "pgs001", "PGZ001"])
def test_unknown_code_is_rejected(code: str) -> None:
    with pytest.raises(CorpusError, match=rf"code '{code}' is not one the corpus may expect"):
        _check_one(_with_diagnostic(code=code, pointer=""))


@pytest.mark.parametrize("pointer", ["spec", "/spec/~2", "#/spec"])
def test_malformed_pointer_is_rejected(pointer: str) -> None:
    with pytest.raises(CorpusError, match=r"is not a JSON pointer"):
        _check_one(_with_diagnostic(code="PGS002", pointer=pointer))


@pytest.mark.parametrize("pointer", ["/metadata", "/spec/steps/1", "/spec/steps/01", "/kind/x"])
def test_pointer_outside_the_manifest_is_rejected(pointer: str) -> None:
    with pytest.raises(CorpusError, match=r"addresses no value of the manifest"):
        _check_one(_with_diagnostic(code="PGS002", pointer=pointer))


def test_expected_on_another_code_is_rejected() -> None:
    entry = _with_diagnostic(code="PGS003", pointer="/kind", expected="one of Process")
    with pytest.raises(CorpusError, match=r"PGS003 has no `expected`"):
        _check_one(entry)


def test_entry_without_diagnostics_is_rejected() -> None:
    entry = _entry()
    entry["diagnostics"] = []
    with pytest.raises(CorpusError, match=r"needs at least one diagnostic"):
        _check_one(entry)


def test_repeated_diagnostic_is_rejected() -> None:
    entry = _entry()
    entry["diagnostics"] = [{"code": "PGS001", "pointer": ""}, {"code": "PGS001", "pointer": ""}]
    with pytest.raises(CorpusError, match=r"two expected diagnostics share code and pointer"):
        _check_one(entry)


def test_unknown_section_is_rejected() -> None:
    entry = _entry()
    entry["section"] = {"file": "docs/conventions.md", "heading": "Codes"}
    with pytest.raises(CorpusError, match=r"'Codes' is not a known section"):
        _check_one(entry)


@pytest.mark.parametrize("entry_id", ["seed", "schema--seed", "Schema-seed", "assign-seed"])
def test_bad_id_is_rejected(entry_id: str) -> None:
    with pytest.raises(CorpusError, match=r"id is not kebab-case beginning with `schema-`"):
        _check_one(_entry(entry_id))


@pytest.mark.parametrize("reason", ["", "No full stop", "Two lines.\nOf reason."])
def test_reason_not_one_sentence_is_rejected(reason: str) -> None:
    entry = _entry()
    entry["reason"] = reason
    with pytest.raises(CorpusError, match=r"reason is not one sentence on one line"):
        _check_one(entry)


def test_duplicate_id_is_rejected() -> None:
    files = [("a.yaml", _file(_entry())), ("b.yaml", _file(_entry()))]
    with pytest.raises(CorpusError, match=r"b\.yaml: schema-seed: duplicate id, first in a\.yaml"):
        check_corpus(files, 0)


def test_count_below_minimum_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"1 entries, fewer than 40"):
        check_corpus([("seed.yaml", _file(_entry()))])


def test_empty_corpus_and_empty_file_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"the corpus holds no files"):
        check_corpus([], 0)
    with pytest.raises(CorpusError, match=r"seed\.yaml: the file holds no entries"):
        check_corpus([("seed.yaml", _file())], 0)


def test_unreadable_file_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"seed\.yaml: not readable as YAML"):
        check_corpus([("seed.yaml", "entries: [")], 0)
