"""Checks of the static-rule corpus in tests/corpus/static: its entries are well formed.

The corpus pairs a world of manifests with the verdict that the static rules of the specification
give for it. These tests check the corpus itself and nothing else: they validate no world.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest
import yaml
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

CORPUS_DIR = Path(__file__).resolve().parents[1] / "corpus" / "static"

VALIDATION = "docs/validation.md"
# The sections of the catalogue of static validation, as (file, heading).
SECTIONS = frozenset(
    (VALIDATION, heading)
    for heading in (
        "Reading and schema validity",
        "Identity and reference resolution",
        "Type-check of every edge",
        "Expressions and scope",
        "Reachability",
        "Termination",
        "Connections and secrets",
        "Effects",
        "Versions, packages and the lockfile",
        "Further rules of processes",
        "Further rules of skills and agents",
        "Further rules of triggers and environments",
        "Further rules of suites and policies",
    )
)

CATALOGUE = frozenset(f"PGV{number:03d}" for number in range(1, 123))
# The rules that need the context N, what an engine supports: no data can exercise them.
ENGINE_SPECIFIC = frozenset({"PGV022", "PGV042", "PGV091", "PGV095"})
RULES = CATALOGUE - ENGINE_SPECIFIC
WARNINGS = frozenset({"PGV024", "PGV055", "PGV064", "PGV089", "PGV099", "PGV101"})
OTHER_CODE = re.compile(r"^PG[SX][0-9]{3}$")
STATES = frozenset({"draft", "validated", "verified", "released", "deprecated", "retired"})

ID_PATTERN = re.compile(r"^static-(pgv[0-9]{3})(-[a-z0-9]+)+$")
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$")
FILE_PATTERN = re.compile(r"^[^/]+(/[^/]+)*$")
POINTER_PATTERN = re.compile(r"^(/([^/~]|~[01])*)*$")

MIN_COUNTEREXAMPLES = 110
MIN_RULES = 100
MIN_NEAR_MISSES = 40


class CorpusError(Exception):
    """The corpus is not well formed; the message names every cause."""


class Strict(BaseModel):
    """A closed, strict, frozen model."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Section(Strict):
    """The section of the specification that decides an entry."""

    file: str
    heading: str


class BytesFile(Strict):
    """A file given by the bytes its base64 text encodes."""

    type: Literal["bytes"]
    base64: str


class LinkFile(Strict):
    """A symbolic link to the path in `target`."""

    type: Literal["link"]
    target: str


class Environment(Strict):
    """The context E: the environment checked for, its secrets and its principals."""

    name: str
    secrets: list[str] = []
    principals: list[str] = []


class Version(Strict):
    """A version applied to the registry before, with its state."""

    manifest: dict[str, JsonValue]
    state: str


class Transition(Strict):
    """A requested change of the state of one version."""

    kind: str
    name: str
    version: str
    to: str


class Registry(Strict):
    """The context R."""

    versions: list[Version]
    transition: Transition | None = None


class Given(Strict):
    """The world of an entry, in the shape of the `given` of a validation case."""

    manifests: dict[str, JsonValue]
    files: dict[str, str | BytesFile | LinkFile] | None = None
    environment: Environment | None = None
    registry: Registry | None = None
    now: str | None = None


class Diagnostic(Strict):
    """An expected diagnostic."""

    code: str
    pointer: str
    source: str
    severity: Literal["error", "warning", "info"]


class Expect(Strict):
    """The verdict, in the shape of the `expect` of a validation case."""

    outcome: Literal["valid", "invalid"]
    diagnostics: list[Diagnostic] = []
    additionalDiagnostics: Literal["forbidden", "allowed"] = "forbidden"  # noqa: N815 - the case format's name


class Entry(Strict):
    """One entry: a world, its verdict, and the rule and section it follows."""

    id: str
    rule: str
    section: Section
    reason: str
    given: Given
    expect: Expect

    @property
    def is_counterexample(self) -> bool:
        """Whether the entry expects a diagnostic of its own rule."""
        return any(d.code == self.rule for d in self.expect.diagnostics)


class CorpusFile(Strict):
    """One file of the corpus: a list of entries."""

    entries: list[Entry]


@dataclass(frozen=True)
class Counts:
    """What the check counted."""

    files: int
    entries: int
    counterexamples: int
    rules: int
    near_misses: int

    def describe(self) -> str:
        """Return the counts as one line."""
        return (
            f"{self.files} files, {self.entries} entries, {self.counterexamples} counterexamples"
            f" of {self.rules} rules, {self.near_misses} near-misses"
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


def check_diagnostic(diagnostic: Diagnostic, given: Given) -> list[str]:
    """Return what is wrong with one expected diagnostic."""
    problems: list[str] = []
    code = diagnostic.code
    if code in CATALOGUE:
        severity = "warning" if code in WARNINGS else "error"
        if diagnostic.severity != severity:
            problems.append(f"{code} has the severity {severity}, not {diagnostic.severity}")
    elif not OTHER_CODE.fullmatch(code):
        problems.append(f"code {code!r} is not a code of the areas S, V or X")
    files = given.files or {}
    if not POINTER_PATTERN.fullmatch(diagnostic.pointer):
        problems.append(f"pointer {diagnostic.pointer!r} is not a JSON pointer")
    elif diagnostic.source in given.manifests:
        if not resolves(given.manifests[diagnostic.source], diagnostic.pointer):
            problems.append(
                f"pointer {diagnostic.pointer!r} addresses no value of {diagnostic.source}"
            )
    elif diagnostic.source not in files:
        problems.append(f"source {diagnostic.source!r} is no manifest or file of the world")
    return problems


def check_given(given: Given) -> list[str]:
    """Return what is wrong with the world of an entry."""
    problems: list[str] = []
    if not given.manifests:
        problems.append("the world holds no manifest")
    problems += [
        f"manifest name {n!r} is not a lower-case relative path"
        for n in given.manifests
        if not NAME_PATTERN.fullmatch(n)
    ]
    problems += [
        f"file name {n!r} is not a relative path"
        for n in given.files or {}
        if not FILE_PATTERN.fullmatch(n) or n.startswith("./") or "/../" in f"/{n}/"
    ]
    if set(given.manifests) & set(given.files or {}):
        problems.append("a name is both a manifest and a file")
    if given.environment is not None:
        environments = {
            str(metadata.get("name"))
            for manifest in given.manifests.values()
            if isinstance(manifest, dict) and manifest.get("kind") == "Environment"
            for metadata in [manifest.get("metadata")]
            if isinstance(metadata, dict) and isinstance(metadata.get("name"), str)
        }
        if given.environment.name not in environments:
            problems.append(
                f"environment {given.environment.name!r} is no Environment of the world"
            )
    if given.registry is not None:
        states = [v.state for v in given.registry.versions]
        if given.registry.transition is not None:
            states.append(given.registry.transition.to)
        problems += [
            f"state {s!r} is not a state of the lifecycle" for s in states if s not in STATES
        ]
    return problems


def check_expect(entry: Entry) -> list[str]:
    """Return what is wrong with the verdict of an entry."""
    problems: list[str] = []
    expect = entry.expect
    errors = [d for d in expect.diagnostics if d.severity == "error"]
    if expect.outcome == "invalid" and not errors:
        problems.append("an invalid outcome needs a diagnostic of severity error")
    if expect.outcome == "valid" and errors:
        problems.append("a valid outcome cannot expect a diagnostic of severity error")
    places = [(d.code, d.pointer, d.source) for d in expect.diagnostics]
    if len(set(places)) != len(places):
        problems.append("two expected diagnostics share code, pointer and source")
    if expect.additionalDiagnostics == "allowed" and not entry.is_counterexample:
        problems.append("a near-miss must state its whole verdict, so it cannot allow more")
    for diagnostic in expect.diagnostics:
        problems += check_diagnostic(diagnostic, entry.given)
    return problems


def check_entry(entry: Entry) -> list[str]:
    """Return what is wrong with one entry, empty when nothing is."""
    problems: list[str] = []
    match = ID_PATTERN.fullmatch(entry.id)
    if match is None:
        problems.append("id is not kebab-case beginning with `static-` and a code")
    elif match.group(1).upper() != entry.rule:
        problems.append(f"id names {match.group(1).upper()}, but the rule is {entry.rule}")
    if entry.rule not in RULES:
        problems.append(f"rule {entry.rule!r} is not a code of the catalogue that data can reach")
    if (entry.section.file, entry.section.heading) not in SECTIONS:
        problems.append(
            f"section {entry.section.file}: {entry.section.heading!r} is not a known section"
        )
    if not entry.reason.strip() or "\n" in entry.reason or not entry.reason.endswith("."):
        problems.append("reason is not one sentence on one line")
    if "-near-" in entry.id and entry.is_counterexample:
        problems.append("a near-miss expects a diagnostic of its own rule")
    if "-near-" not in entry.id and not entry.is_counterexample:
        problems.append("a counterexample does not expect a diagnostic of its own rule")
    return problems + check_given(entry.given) + check_expect(entry)


def check_corpus(
    files: Sequence[tuple[str, str]],
    minimums: tuple[int, int, int] = (MIN_COUNTEREXAMPLES, MIN_RULES, MIN_NEAR_MISSES),
) -> Counts:
    """Check every file of the corpus and its totals; raise CorpusError naming every cause."""
    if not files:
        raise CorpusError("the corpus holds no files")
    problems: list[str] = []
    first_file: dict[str, str] = {}
    entries = counterexamples = near_misses = 0
    rules: set[str] = set()
    for name, text in files:
        headings: set[str] = set()
        for entry in parse_file(name, text):
            problems += [f"{name}: {entry.id}: {p}" for p in check_entry(entry)]
            if entry.id in first_file:
                problems.append(
                    f"{name}: {entry.id}: duplicate id, first in {first_file[entry.id]}"
                )
            first_file.setdefault(entry.id, name)
            headings.add(entry.section.heading)
            entries += 1
            if entry.is_counterexample:
                counterexamples += 1
                rules.add(entry.rule)
            else:
                near_misses += 1
        if len(headings) > 1:
            problems.append(f"{name}: the file mixes the sections {sorted(headings)}")
    counts = Counts(len(files), entries, counterexamples, len(rules), near_misses)
    least_counterexamples, least_rules, least_near_misses = minimums
    if entries == 0:
        problems.append("the corpus holds no entries")
    if counterexamples < least_counterexamples:
        problems.append(f"{counterexamples} counterexamples, fewer than {least_counterexamples}")
    if len(rules) < least_rules:
        problems.append(f"{len(rules)} rules with a counterexample, fewer than {least_rules}")
    if near_misses < least_near_misses:
        problems.append(f"{near_misses} near-misses, fewer than {least_near_misses}")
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
    print(f"static corpus: {counts.describe()}")
    assert counts.counterexamples >= MIN_COUNTEREXAMPLES
    assert counts.rules >= MIN_RULES
    assert counts.near_misses >= MIN_NEAR_MISSES


# --- Seeded violations: each must be rejected with a message that names its cause. ---------------

NONE = (0, 0, 0)
PROCESS = {
    "apiVersion": "processgrid/v1alpha1",
    "kind": "Process",
    "metadata": {"name": "intake", "version": "1.0.0"},
    "spec": {"start": "done", "steps": {"done": {"kind": "end"}}},
}


def _entry(entry_id: str = "static-pgv077-seed") -> dict[str, object]:
    return {
        "id": entry_id,
        "rule": "PGV077",
        "section": {"file": VALIDATION, "heading": "Further rules of processes"},
        "reason": "A seeded entry.",
        "given": {"manifests": {"processes/intake.yaml": PROCESS}},
        "expect": {
            "outcome": "invalid",
            "diagnostics": [
                {
                    "code": "PGV077",
                    "pointer": "/spec/steps/done",
                    "source": "processes/intake.yaml",
                    "severity": "error",
                }
            ],
        },
    }


def _near(entry_id: str = "static-pgv077-near-seed") -> dict[str, object]:
    entry = _entry(entry_id)
    entry["expect"] = {"outcome": "valid"}
    return entry


def _file(*entries: dict[str, object]) -> str:
    # JSON text is YAML text too, and json is typed where the YAML writer is not.
    return json.dumps({"entries": list(entries)}, indent=2)


def _check_one(entry: dict[str, object]) -> Counts:
    return check_corpus([("seed.yaml", _file(entry))], NONE)


def _diagnostic(**changes: str) -> dict[str, str]:
    diagnostic = {
        "code": "PGV077",
        "pointer": "/spec/steps/done",
        "source": "processes/intake.yaml",
        "severity": "error",
    }
    return diagnostic | changes


def _with_diagnostics(*diagnostics: dict[str, str], outcome: str = "invalid") -> dict[str, object]:
    entry = _entry()
    entry["expect"] = {"outcome": outcome, "diagnostics": list(diagnostics)}
    return entry


def _with_diagnostic(**changes: str) -> dict[str, object]:
    return _with_diagnostics(_diagnostic(**changes))


def test_seed_entries_are_accepted() -> None:
    counts = check_corpus([("seed.yaml", _file(_entry(), _near()))], NONE)
    assert (counts.counterexamples, counts.rules, counts.near_misses) == (1, 1, 1)


def test_world_with_contexts_is_accepted() -> None:
    entry = _entry()
    environment: dict[str, object] = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Environment",
        "metadata": {"name": "prod"},
        "spec": {},
    }
    entry["given"] = {
        "manifests": {"processes/intake.yaml": PROCESS, "environments/prod.yaml": environment},
        "files": {"a.md": "text", "b.bin": {"type": "bytes", "base64": "/w=="}},
        "environment": {"name": "prod", "secrets": ["lab/x"], "principals": ["user:a"]},
        "registry": {"versions": [{"manifest": PROCESS, "state": "draft"}]},
        "now": "2026-12-14T09:00:00Z",
    }
    assert _check_one(entry).entries == 1


@pytest.mark.parametrize("member", ["id", "rule", "section", "reason", "given", "expect"])
def test_missing_member_is_rejected(member: str) -> None:
    entry = _entry()
    del entry[member]
    with pytest.raises(CorpusError, match=rf"entries\.0\.{member}: Field required"):
        _check_one(entry)


def test_unknown_member_is_rejected() -> None:
    entry = _entry()
    entry["verdict"] = "invalid"
    with pytest.raises(CorpusError, match=r"entries\.0\.verdict: Extra inputs are not permitted"):
        _check_one(entry)


def test_unknown_member_of_given_is_rejected() -> None:
    entry = _entry()
    entry["given"] = {"manifests": {"processes/intake.yaml": PROCESS}, "clock": "now"}
    with pytest.raises(CorpusError, match=r"given\.clock: Extra inputs are not permitted"):
        _check_one(entry)


def test_diagnostic_without_source_is_rejected() -> None:
    entry = _entry()
    entry["expect"] = {
        "outcome": "invalid",
        "diagnostics": [{"code": "PGV077", "pointer": "", "severity": "error"}],
    }
    with pytest.raises(CorpusError, match=r"diagnostics\.0\.source: Field required"):
        _check_one(entry)


@pytest.mark.parametrize("rule", ["PGV123", "PGV000", "PGV042", "PGS001", "pgv077"])
def test_unknown_rule_is_rejected(rule: str) -> None:
    entry = _entry()
    entry["rule"] = rule
    with pytest.raises(CorpusError, match=r"is not a code of the catalogue that data can reach"):
        _check_one(entry)


def test_id_naming_another_rule_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"id names PGV076, but the rule is PGV077"):
        _check_one(_entry("static-pgv076-seed"))


@pytest.mark.parametrize(
    "entry_id", ["seed", "static-seed", "validation-pgv077-seed", "static-pgv77-a"]
)
def test_bad_id_is_rejected(entry_id: str) -> None:
    with pytest.raises(CorpusError, match=r"id is not kebab-case"):
        _check_one(_entry(entry_id))


def test_duplicate_id_is_rejected() -> None:
    files = [("a.yaml", _file(_entry())), ("b.yaml", _file(_entry()))]
    with pytest.raises(
        CorpusError, match=r"b\.yaml: static-pgv077-seed: duplicate id, first in a\.yaml"
    ):
        check_corpus(files, NONE)


def test_unknown_section_is_rejected() -> None:
    entry = _entry()
    entry["section"] = {"file": VALIDATION, "heading": "The catalogue"}
    with pytest.raises(CorpusError, match=r"'The catalogue' is not a known section"):
        _check_one(entry)


def test_file_mixing_sections_is_rejected() -> None:
    other = _near()
    other["section"] = {"file": VALIDATION, "heading": "Reachability"}
    with pytest.raises(CorpusError, match=r"seed\.yaml: the file mixes the sections"):
        check_corpus([("seed.yaml", _file(_entry(), other))], NONE)


@pytest.mark.parametrize("reason", ["", "No full stop", "Two lines.\nOf reason."])
def test_reason_not_one_sentence_is_rejected(reason: str) -> None:
    entry = _entry()
    entry["reason"] = reason
    with pytest.raises(CorpusError, match=r"reason is not one sentence on one line"):
        _check_one(entry)


def test_wrong_severity_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"PGV077 has the severity error, not warning"):
        _check_one(_with_diagnostic(severity="warning"))


def test_unknown_code_of_diagnostic_is_rejected() -> None:
    entry = _with_diagnostics(_diagnostic(), _diagnostic(code="PGZ001"))
    with pytest.raises(CorpusError, match=r"code 'PGZ001' is not a code of the areas S, V or X"):
        _check_one(entry)


def test_unknown_source_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"source 'processes/other\.yaml' is no manifest or file"):
        _check_one(_with_diagnostic(source="processes/other.yaml"))


@pytest.mark.parametrize("pointer", ["/spec/steps/later", "/metadata/version/0", "/spec/steps/01"])
def test_pointer_outside_the_manifest_is_rejected(pointer: str) -> None:
    with pytest.raises(CorpusError, match=r"addresses no value of processes/intake\.yaml"):
        _check_one(_with_diagnostic(pointer=pointer))


@pytest.mark.parametrize("pointer", ["spec", "/spec/~2", "#/spec"])
def test_malformed_pointer_is_rejected(pointer: str) -> None:
    with pytest.raises(CorpusError, match=r"is not a JSON pointer"):
        _check_one(_with_diagnostic(pointer=pointer))


def test_invalid_outcome_without_error_is_rejected() -> None:
    entry = _entry()
    entry["expect"] = {"outcome": "invalid"}
    with pytest.raises(
        CorpusError, match=r"an invalid outcome needs a diagnostic of severity error"
    ):
        _check_one(entry)


def test_valid_outcome_with_error_is_rejected() -> None:
    entry = _with_diagnostics(_diagnostic(), outcome="valid")
    with pytest.raises(
        CorpusError, match=r"a valid outcome cannot expect a diagnostic of severity"
    ):
        _check_one(entry)


def test_repeated_diagnostic_is_rejected() -> None:
    entry = _with_diagnostics(_diagnostic(), _diagnostic())
    with pytest.raises(
        CorpusError, match=r"two expected diagnostics share code, pointer and source"
    ):
        _check_one(entry)


def test_near_miss_allowing_more_is_rejected() -> None:
    entry = _near()
    entry["expect"] = {"outcome": "valid", "additionalDiagnostics": "allowed"}
    with pytest.raises(CorpusError, match=r"a near-miss must state its whole verdict"):
        _check_one(entry)


def test_near_miss_expecting_its_rule_is_rejected() -> None:
    entry = _entry("static-pgv077-near-seed")
    with pytest.raises(CorpusError, match=r"a near-miss expects a diagnostic of its own rule"):
        _check_one(entry)


def test_counterexample_without_its_rule_is_rejected() -> None:
    entry = _entry()
    entry["expect"] = {"outcome": "valid"}
    with pytest.raises(
        CorpusError, match=r"a counterexample does not expect a diagnostic of its own"
    ):
        _check_one(entry)


def test_environment_not_in_world_is_rejected() -> None:
    entry = _near()
    entry["given"] = {
        "manifests": {"processes/intake.yaml": PROCESS},
        "environment": {"name": "prod"},
    }
    with pytest.raises(CorpusError, match=r"environment 'prod' is no Environment of the world"):
        _check_one(entry)


def test_unknown_state_is_rejected() -> None:
    entry = _near()
    entry["given"] = {
        "manifests": {"processes/intake.yaml": PROCESS},
        "registry": {"versions": [{"manifest": PROCESS, "state": "archived"}]},
    }
    with pytest.raises(CorpusError, match=r"state 'archived' is not a state of the lifecycle"):
        _check_one(entry)


@pytest.mark.parametrize("name", ["Processes/intake.yaml", "/intake.yaml", "a//b.yaml"])
def test_bad_manifest_name_is_rejected(name: str) -> None:
    entry = _near()
    entry["given"] = {"manifests": {name: PROCESS}}
    with pytest.raises(CorpusError, match=r"manifest name .* is not a lower-case relative path"):
        _check_one(entry)


@pytest.mark.parametrize("name", ["/README.md", "a//b.md", "../b.md", "a/../b.md"])
def test_bad_file_name_is_rejected(name: str) -> None:
    entry = _near()
    entry["given"] = {"manifests": {"processes/intake.yaml": PROCESS}, "files": {name: "text"}}
    with pytest.raises(CorpusError, match=r"file name .* is not a relative path"):
        _check_one(entry)


def test_name_both_manifest_and_file_is_rejected() -> None:
    entry = _near()
    entry["given"] = {"manifests": {"a.yaml": PROCESS}, "files": {"a.yaml": "text"}}
    with pytest.raises(CorpusError, match=r"a name is both a manifest and a file"):
        _check_one(entry)


def test_world_without_manifest_is_rejected() -> None:
    entry = _near()
    entry["given"] = {"manifests": {}}
    with pytest.raises(CorpusError, match=r"the world holds no manifest"):
        _check_one(entry)


def test_counts_below_minimums_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"1 counterexamples, fewer than 110") as caught:
        check_corpus([("seed.yaml", _file(_entry()))])
    assert "1 rules with a counterexample, fewer than 100" in str(caught.value)
    assert "0 near-misses, fewer than 40" in str(caught.value)


def test_empty_corpus_and_empty_file_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"the corpus holds no files"):
        check_corpus([], NONE)
    with pytest.raises(CorpusError, match=r"seed\.yaml: the file holds no entries"):
        check_corpus([("seed.yaml", _file())], NONE)


def test_unreadable_file_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"seed\.yaml: not readable as YAML"):
        check_corpus([("seed.yaml", "entries: [")], NONE)
