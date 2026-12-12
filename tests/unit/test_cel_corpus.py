"""Checks of the expression corpus in tests/corpus/cel: its entries are well formed.

The corpus pairs an expression and the typed values it reads with the outcome that the
expression profile of the specification gives. These tests check the corpus itself and nothing
else: they evaluate no expression.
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

CORPUS_DIR = Path(__file__).resolve().parents[1] / "corpus" / "cel"

PROFILE = "profiles/expression-cel.md"
# The sections of the expression profile whose rules decide an outcome, by heading.
SECTIONS = frozenset(
    {
        (PROFILE, heading)
        for heading in (
            "Relationship to CEL",
            "Grammar",
            "Lexis",
            "From JSON values to CEL values",
            "From CEL values and types back to JSON",
            "The schema of an expression",
            "Scopes",
            "Names, fields and indexes",
            "Narrowing",
            "Operators and calls",
            "Operators",
            "Functions",
            "Functions of the extension libraries",
            "Conversions",
            "Patterns",
            "Macros",
            "What is removed from CEL",
            "Logical operators and errors",
            "Numbers, decimals and money",
            "Codes",
            "Mistakes carried over from other languages",
            "Limits",
        )
    }
)

OUTCOMES = ("value", "static-error", "evaluation-error")
VARIABLES = frozenset({"input", "state", "steps", "trigger"})
# The codes of the expression profile: syntax, mistakes and type errors are found before
# evaluation, the codes from PGX301 on during it.
STATIC_CODES = frozenset(
    {f"PGX{n:03d}" for n in range(1, 10)}
    | {f"PGX{n:03d}" for n in range(101, 120)}
    | {f"PGX{n:03d}" for n in range(201, 219)}
)
EVALUATION_CODES = frozenset({f"PGX{n:03d}" for n in range(301, 311)})
ID_PATTERN = re.compile(r"^cel(-[a-z0-9]+)+$")


@dataclass(frozen=True)
class Minimums:
    """The smallest totals the corpus must reach."""

    entries: int
    errors: int


MINIMUMS = Minimums(entries=150, errors=40)
NO_MINIMUMS = Minimums(entries=0, errors=0)


class CorpusError(Exception):
    """The corpus is not well formed; the message names every cause."""


class Section(BaseModel):
    """The section of the specification that decides an entry."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    file: str
    heading: str


class Variable(BaseModel):
    """A variable the expression reads: its schema and, where it is evaluated, its value."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    # `schema` is a method of BaseModel, so the member is held under another name.
    variable_schema: dict[str, JsonValue] = Field(alias="schema")
    value: JsonValue = None


class Expected(BaseModel):
    """The outcome: a value with its schema, or the code of an error."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    outcome: Literal["value", "static-error", "evaluation-error"]
    value: JsonValue = None
    type: dict[str, JsonValue] | None = None
    code: str | None = None


class Entry(BaseModel):
    """One entry: an expression, its variables and its outcome."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: str
    expression: str
    variables: dict[str, Variable] = {}
    expected: Expected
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
    by_outcome: dict[str, int]

    @property
    def errors(self) -> int:
        """The entries whose outcome is an error."""
        return self.entries - self.by_outcome.get("value", 0)

    def describe(self) -> str:
        """Return the counts as one line."""
        outcomes = ", ".join(f"{name} {self.by_outcome.get(name, 0)}" for name in OUTCOMES)
        return f"{self.files} files, {self.entries} entries ({outcomes})"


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


def check_expected(expected: Expected) -> list[str]:
    """Return what is wrong with the outcome of an entry."""
    given = expected.model_fields_set - {"outcome"}
    if expected.outcome == "value":
        problems = [
            f"a value outcome lacks `{key}`" for key in ("value", "type") if key not in given
        ]
        if "code" in given:
            problems.append("a value outcome has a `code`")
        return problems
    problems = [f"an error outcome has `{key}`" for key in ("value", "type") if key in given]
    codes = STATIC_CODES if expected.outcome == "static-error" else EVALUATION_CODES
    if expected.code is None:
        problems.append("an error outcome lacks `code`")
    elif expected.code not in codes:
        problems.append(f"code {expected.code!r} is not a code of a {expected.outcome}")
    return problems


def check_entry(entry: Entry) -> list[str]:
    """Return what is wrong with one entry, empty when nothing is."""
    problems: list[str] = []
    if not ID_PATTERN.match(entry.id):
        problems.append("id is not kebab-case beginning with `cel-`")
    if not entry.expression.strip():
        problems.append("the expression is empty")
    if (entry.section.file, entry.section.heading) not in SECTIONS:
        problems.append(
            f"section {entry.section.file}: {entry.section.heading!r} is not a known section"
        )
    if not entry.reason.strip() or "\n" in entry.reason or not entry.reason.endswith("."):
        problems.append("reason is not one sentence on one line")
    problems += [
        f"variable {name!r} is not a scope" for name in entry.variables if name not in VARIABLES
    ]
    if entry.expected.outcome != "static-error":
        problems += [
            f"variable {name!r} has no value, and the expression is evaluated"
            for name, variable in entry.variables.items()
            if "value" not in variable.model_fields_set
        ]
    return problems + check_expected(entry.expected)


def _case(entry: Entry) -> str:
    variables = {
        name: [variable.variable_schema, variable.value]
        for name, variable in entry.variables.items()
    }
    return json.dumps([entry.expression, variables], sort_keys=True)


def check_corpus(files: Sequence[tuple[str, str]], minimums: Minimums = MINIMUMS) -> Counts:
    """Check every file of the corpus and its totals; raise CorpusError naming every cause."""
    if not files:
        raise CorpusError("the corpus holds no files")
    problems: list[str] = []
    first_file: dict[str, str] = {}
    cases: dict[str, str] = {}
    by_outcome: Counter[str] = Counter()
    for name, text in files:
        for entry in parse_file(name, text):
            problems += [f"{name}: {entry.id}: {p}" for p in check_entry(entry)]
            if entry.id in first_file:
                problems.append(
                    f"{name}: {entry.id}: duplicate id, first in {first_file[entry.id]}"
                )
            first_file.setdefault(entry.id, name)
            case = _case(entry)
            if case in cases:
                problems.append(f"{name}: {entry.id}: the same inputs as {cases[case]}")
            cases.setdefault(case, entry.id)
            by_outcome[entry.expected.outcome] += 1
    counts = Counts(len(files), by_outcome.total(), dict(by_outcome))
    if counts.entries == 0:
        problems.append("the corpus holds no entries")
    if counts.entries < minimums.entries:
        problems.append(f"{counts.entries} entries, fewer than {minimums.entries}")
    if counts.errors < minimums.errors:
        problems.append(f"{counts.errors} error entries, fewer than {minimums.errors}")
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
    print(f"expression corpus: {counts.describe()}")
    assert counts.entries >= MINIMUMS.entries


# --- Seeded violations: each must be rejected with a message that names its cause. ---------------

INPUT: dict[str, object] = {
    "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    "value": {},
}


def _entry(entry_id: str = "cel-seed", outcome: str = "value") -> dict[str, object]:
    expected: dict[str, object] = {"outcome": outcome}
    if outcome == "value":
        expected |= {"value": 2, "type": {"type": "integer"}}
    else:
        expected["code"] = "PGX201" if outcome == "static-error" else "PGX301"
    return {
        "id": entry_id,
        "expression": "1 + 1",
        "variables": {"input": dict(INPUT)},
        "expected": expected,
        "section": {"file": PROFILE, "heading": "Operators"},
        "reason": "A seeded entry.",
    }


def _file(*entries: dict[str, object]) -> str:
    # JSON text is YAML text too, and json is typed where the YAML writer is not.
    return json.dumps({"entries": list(entries)}, indent=2)


def _check_one(entry: dict[str, object]) -> Counts:
    return check_corpus([("seed.yaml", _file(entry))], NO_MINIMUMS)


@pytest.mark.parametrize("outcome", OUTCOMES)
def test_seed_entries_are_accepted(outcome: str) -> None:
    assert _check_one(_entry(outcome=outcome)).by_outcome == {outcome: 1}


def test_entry_without_variables_is_accepted() -> None:
    entry = _entry()
    del entry["variables"]
    assert _check_one(entry).entries == 1


def test_static_error_needs_no_values() -> None:
    entry = _entry(outcome="static-error")
    entry["variables"] = {"input": {"schema": {"type": "integer"}}}
    assert _check_one(entry).errors == 1


@pytest.mark.parametrize("member", ["id", "expression", "expected", "section", "reason"])
def test_missing_member_is_rejected(member: str) -> None:
    entry = _entry()
    del entry[member]
    with pytest.raises(CorpusError, match=rf"entries\.0\.{member}: Field required"):
        _check_one(entry)


def test_unknown_member_is_rejected() -> None:
    entry = _entry()
    entry["language"] = "cel"
    with pytest.raises(CorpusError, match=r"entries\.0\.language: Extra inputs are not permitted"):
        _check_one(entry)


def test_variable_without_schema_is_rejected() -> None:
    entry = _entry()
    entry["variables"] = {"input": {"value": 1}}
    with pytest.raises(CorpusError, match=r"variables\.input\.schema: Field required"):
        _check_one(entry)


@pytest.mark.parametrize("outcome", ["value", "evaluation-error"])
def test_evaluated_variable_without_value_is_rejected(outcome: str) -> None:
    entry = _entry(outcome=outcome)
    entry["variables"] = {"input": {"schema": {"type": "integer"}}}
    with pytest.raises(CorpusError, match=r"variable 'input' has no value"):
        _check_one(entry)


def test_unknown_variable_is_rejected() -> None:
    entry = _entry()
    entry["variables"] = {"item": dict(INPUT)}
    with pytest.raises(CorpusError, match=r"variable 'item' is not a scope"):
        _check_one(entry)


@pytest.mark.parametrize("outcome", ["type-error", "error", "absent", ""])
def test_unknown_outcome_is_rejected(outcome: str) -> None:
    entry = _entry()
    entry["expected"] = {"outcome": outcome, "code": "PGX201"}
    with pytest.raises(CorpusError, match=r"expected\.outcome: Input should be 'value'"):
        _check_one(entry)


@pytest.mark.parametrize("missing", ["value", "type"])
def test_value_outcome_without_value_or_type_is_rejected(missing: str) -> None:
    entry = _entry()
    expected = {"outcome": "value", "value": 2, "type": {"type": "integer"}}
    del expected[missing]
    entry["expected"] = expected
    with pytest.raises(CorpusError, match=rf"a value outcome lacks `{missing}`"):
        _check_one(entry)


def test_null_value_counts_as_present() -> None:
    entry = _entry()
    entry["expected"] = {"outcome": "value", "value": None, "type": {"type": "null"}}
    assert _check_one(entry).entries == 1


def test_value_outcome_with_code_is_rejected() -> None:
    entry = _entry()
    entry["expected"] = {"outcome": "value", "value": 2, "type": {}, "code": "PGX201"}
    with pytest.raises(CorpusError, match=r"a value outcome has a `code`"):
        _check_one(entry)


def test_error_outcome_with_value_is_rejected() -> None:
    entry = _entry()
    entry["expected"] = {"outcome": "evaluation-error", "code": "PGX301", "value": 1}
    with pytest.raises(CorpusError, match=r"an error outcome has `value`"):
        _check_one(entry)


def test_error_outcome_without_code_is_rejected() -> None:
    entry = _entry()
    entry["expected"] = {"outcome": "static-error"}
    with pytest.raises(CorpusError, match=r"an error outcome lacks `code`"):
        _check_one(entry)


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        ("static-error", "PGX301"),
        ("static-error", "PGX010"),
        ("static-error", "PGX219"),
        ("evaluation-error", "PGX201"),
        ("evaluation-error", "PGX311"),
        ("evaluation-error", "PGS001"),
    ],
)
def test_code_of_another_stage_is_rejected(outcome: str, code: str) -> None:
    entry = _entry()
    entry["expected"] = {"outcome": outcome, "code": code}
    with pytest.raises(CorpusError, match=rf"code '{code}' is not a code of a {outcome}"):
        _check_one(entry)


def test_empty_expression_is_rejected() -> None:
    entry = _entry()
    entry["expression"] = "  "
    with pytest.raises(CorpusError, match=r"the expression is empty"):
        _check_one(entry)


def test_unknown_section_is_rejected() -> None:
    entry = _entry()
    entry["section"] = {"file": "docs/expressions.md", "heading": "Operators"}
    with pytest.raises(CorpusError, match=r"docs/expressions\.md: 'Operators' is not a known"):
        _check_one(entry)


@pytest.mark.parametrize("entry_id", ["seed", "cel--seed", "CEL-seed", "expression-seed"])
def test_bad_id_is_rejected(entry_id: str) -> None:
    with pytest.raises(CorpusError, match=r"id is not kebab-case beginning with `cel-`"):
        _check_one(_entry(entry_id))


@pytest.mark.parametrize("reason", ["", "No full stop", "Two lines.\nOf reason."])
def test_reason_not_one_sentence_is_rejected(reason: str) -> None:
    entry = _entry()
    entry["reason"] = reason
    with pytest.raises(CorpusError, match=r"reason is not one sentence on one line"):
        _check_one(entry)


def test_duplicate_id_is_rejected() -> None:
    other = _entry()
    other["expression"] = "2"
    files = [("a.yaml", _file(_entry())), ("b.yaml", _file(other))]
    with pytest.raises(CorpusError, match=r"b\.yaml: cel-seed: duplicate id, first in a\.yaml"):
        check_corpus(files, NO_MINIMUMS)


def test_same_inputs_twice_are_rejected() -> None:
    files = [("seed.yaml", _file(_entry(), _entry("cel-again")))]
    with pytest.raises(CorpusError, match=r"cel-again: the same inputs as cel-seed"):
        check_corpus(files, NO_MINIMUMS)


def test_counts_below_minimums_are_rejected() -> None:
    with pytest.raises(CorpusError) as caught:
        check_corpus([("seed.yaml", _file(_entry()))], MINIMUMS)
    assert "1 entries, fewer than 150" in str(caught.value)
    assert "0 error entries, fewer than 40" in str(caught.value)


def test_empty_corpus_and_empty_file_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"the corpus holds no files"):
        check_corpus([], NO_MINIMUMS)
    with pytest.raises(CorpusError, match=r"seed\.yaml: the file holds no entries"):
        check_corpus([("seed.yaml", _file())], NO_MINIMUMS)


def test_unreadable_file_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"seed\.yaml: not readable as YAML"):
        check_corpus([("seed.yaml", "entries: [")], NO_MINIMUMS)
