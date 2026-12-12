"""Checks of the comparator corpus in tests/corpus/comparator: its entries are well formed.

The corpus pairs the expected output of a conformance case with an actual output and states the
verdict the comparison rules give. These tests check the corpus itself and nothing else: they do
not run any comparison.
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
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

CORPUS_DIR = Path(__file__).resolve().parents[1] / "corpus" / "comparator"

# The headings of conformance/README.md of the specification whose rules decide a comparison.
SECTIONS = frozenset(
    {
        "Comparing JSON values",
        "`validation`",
        "The `expected` member of a diagnostic",
        "Expectations that cannot be met",
        "`expression`",
        "Absent values",
        "The type of an empty list",
        "`decide`",
    }
)

TYPES = ("validation", "expression", "decide")
VERDICTS = ("pass", "fail")
ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
SEVERITIES = frozenset({"error", "warning", "info"})
# The members and patterns of the specification's diagnostic format (diagnostic.schema.json).
DIAGNOSTIC_MEMBERS = frozenset(
    {"code", "severity", "pointer", "source", "span", "message", "expected", "actual", "fix"}
)
CODE_PATTERN = re.compile(r"^PG[A-Z][0-9]{3}$")
POINTER_PATTERN = re.compile(r"^(/([^/~]|~[01])*)*$")


@dataclass(frozen=True)
class Minimums:
    """The smallest totals the corpus must reach."""

    entries: int
    per_type: int
    fail: int


MINIMUMS = Minimums(entries=60, per_type=15, fail=25)
NO_MINIMUMS = Minimums(entries=0, per_type=0, fail=0)


class CorpusError(Exception):
    """The corpus is not well formed; the message names every cause."""


class Entry(BaseModel):
    """One entry: an expected output, an actual output and the verdict that compares them."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: str
    type: Literal["validation", "expression", "decide"]
    section: str
    verdict: Literal["pass", "fail"]
    reason: str
    expected: dict[str, JsonValue]
    actual: dict[str, JsonValue]
    given: dict[str, JsonValue] | None = None


class CorpusFile(BaseModel):
    """One file of the corpus: a list of entries."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    entries: list[Entry]


@dataclass(frozen=True)
class Counts:
    """What the check counted."""

    files: int
    entries: int
    by_type: dict[str, int]
    by_verdict: dict[str, int]

    def describe(self) -> str:
        """Return the counts as one line."""
        types = ", ".join(f"{name} {self.by_type.get(name, 0)}" for name in TYPES)
        verdicts = ", ".join(f"{name} {self.by_verdict.get(name, 0)}" for name in VERDICTS)
        return f"{self.files} files, {self.entries} entries ({types}; {verdicts})"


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


def _keys(value: dict[str, JsonValue], required: set[str], optional: set[str]) -> list[str]:
    problems = [f"lacks `{key}`" for key in sorted(required - value.keys())]
    problems += [f"has unknown `{key}`" for key in sorted(value.keys() - required - optional)]
    return problems


def _objects(value: JsonValue, what: str) -> tuple[list[dict[str, JsonValue]], list[str]]:
    if not isinstance(value, list):
        return [], [f"{what} is not a list"]
    objects = [item for item in value if isinstance(item, dict)]
    if len(objects) != len(value):
        return objects, [f"{what} holds an item that is not an object"]
    return objects, []


def _manifest_names(entry: Entry) -> tuple[set[str], list[str]]:
    manifests = None if entry.given is None else entry.given.get("manifests")
    if not isinstance(manifests, dict) or not manifests:
        return set(), ["a validation entry needs `given.manifests` with at least one manifest"]
    files = None if entry.given is None else entry.given.get("files", {})
    if not isinstance(files, dict):
        return set(manifests), ["`given.files` is not a map from names to contents"]
    return set(manifests) | set(files), []


def _check_expected_diagnostics(
    diagnostics: list[dict[str, JsonValue]], outcome: JsonValue, names: set[str]
) -> list[str]:
    problems: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for diagnostic in diagnostics:
        problems += [
            f"expected diagnostic {p}"
            for p in _keys(diagnostic, {"code", "pointer"}, {"source", "severity", "expected"})
        ]
        severity = diagnostic.get("severity")
        if severity is not None and severity not in SEVERITIES:
            problems.append(f"expected diagnostic has unknown severity {severity!r}")
        if outcome == "valid" and severity == "error":
            problems.append("an expected error contradicts the outcome valid")
        source = diagnostic.get("source")
        if source is None and len(names) > 1:
            problems.append("an expected diagnostic lacks `source` with several documents")
        if source is not None and source not in names:
            problems.append(f"expected source {source!r} is not a given manifest or file")
        if source is None and len(names) == 1:
            source = next(iter(names))
        place = (str(diagnostic.get("code")), str(diagnostic.get("pointer")), str(source))
        if place in seen:
            problems.append(f"two expected diagnostics share code, pointer and source {place}")
        seen.add(place)
    if outcome == "invalid" and (
        not diagnostics or diagnostics[0].get("severity", "error") != "error"
    ):
        problems.append("with the outcome invalid the list must begin with a possible error")
    return problems


def _is_diagnostic(value: JsonValue) -> bool:
    """Whether a value is a diagnostic under the specification's diagnostic format."""
    if not isinstance(value, dict) or value.keys() - DIAGNOSTIC_MEMBERS:
        return False
    code, pointer, message = value.get("code"), value.get("pointer"), value.get("message")
    source, fix = value.get("source", "-"), value.get("fix", {"description": "-"})
    return (
        isinstance(code, str)
        and CODE_PATTERN.fullmatch(code) is not None
        and value.get("severity") in SEVERITIES
        and isinstance(pointer, str)
        and POINTER_PATTERN.fullmatch(pointer) is not None
        and isinstance(message, str)
        and message != ""
        and isinstance(source, str)
        and source != ""
        and isinstance(fix, dict)
        and isinstance(fix.get("description"), str)
    )


def _check_reported_diagnostics(entry: Entry, names: set[str]) -> list[str]:
    actual = entry.actual
    problems = [f"actual {p}" for p in _keys(actual, {"outcome", "diagnostics"}, set())]
    if actual.get("outcome") not in ("valid", "invalid"):
        problems.append("actual `outcome` is not valid or invalid")
    reported = actual.get("diagnostics", [])
    # An output that is not a list of diagnostics is in the corpus on purpose, to show that it
    # never passes; so it is admitted only with the verdict fail.
    if not isinstance(reported, list) or not all(_is_diagnostic(item) for item in reported):
        if entry.verdict != "fail":
            problems.append("a malformed reported diagnostic can only have the verdict fail")
        return problems
    for diagnostic in reported:
        source = diagnostic.get("source") if isinstance(diagnostic, dict) else None
        if source is not None and source not in names:
            problems.append(f"reported source {source!r} is not a given manifest or file")
    return problems


def _check_validation(entry: Entry) -> list[str]:
    names, problems = _manifest_names(entry)
    expected = entry.expected
    problems += [
        f"expected {p}"
        for p in _keys(expected, {"outcome"}, {"diagnostics", "additionalDiagnostics"})
    ]
    outcome = expected.get("outcome")
    if outcome not in ("valid", "invalid"):
        problems.append("expected `outcome` is not valid or invalid")
    if expected.get("additionalDiagnostics", "forbidden") not in ("forbidden", "allowed"):
        problems.append("expected `additionalDiagnostics` is not forbidden or allowed")
    diagnostics, found = _objects(expected.get("diagnostics", []), "expected `diagnostics`")
    problems += found
    problems += _check_expected_diagnostics(diagnostics, outcome, names)
    return problems + _check_reported_diagnostics(entry, names)


EXPRESSION_MEMBERS = {
    "value": {"outcome", "value", "type"},
    "absent": {"outcome", "type"},
    "type-error": {"outcome", "code"},
    "evaluation-error": {"outcome", "code"},
}


def _check_expression_output(output: dict[str, JsonValue], side: str) -> list[str]:
    outcome = output.get("outcome")
    if not isinstance(outcome, str) or outcome not in EXPRESSION_MEMBERS:
        return [f"{side} `outcome` is not one of {sorted(EXPRESSION_MEMBERS)}"]
    members = EXPRESSION_MEMBERS[outcome]
    if side == "actual" and "code" in members and "diagnostics" in output:
        # An engine may report several diagnostics for an error; the actual output then lists
        # them, each with its code, in place of the one `code`.
        problems = [f"{side} {p}" for p in _keys(output, {"outcome", "diagnostics"}, set())]
        reported, found = _objects(output["diagnostics"], f"{side} `diagnostics`")
        problems += found
        if not reported:
            problems.append(f"{side} `diagnostics` is empty")
        if any(not isinstance(item.get("code"), str) for item in reported):
            problems.append(f"a diagnostic of {side} lacks a string `code`")
        return problems
    problems = [f"{side} {p}" for p in _keys(output, members, set())]
    if "type" in members and not isinstance(output.get("type"), dict | bool):
        problems.append(f"{side} `type` is not a schema")
    if "code" in members and not isinstance(output.get("code"), str):
        problems.append(f"{side} `code` is not a string")
    return problems


def _check_expression(entry: Entry) -> list[str]:
    return _check_expression_output(entry.expected, "expected") + _check_expression_output(
        entry.actual, "actual"
    )


def _check_commands(value: JsonValue, side: str) -> list[str]:
    commands, problems = _objects(value, f"{side} `commands`")
    for command in commands:
        kind = command.get("type")
        if not isinstance(kind, str) or not kind:
            problems.append(f"a command of {side} lacks a non-empty string `type`")
    return problems


def _check_decide(entry: Entry) -> list[str]:
    expected, actual = entry.expected, entry.actual
    problems = [f"expected {p}" for p in _keys(expected, {"commands", "order"}, {"match"})]
    if expected.get("order") not in ("ordered", "unordered"):
        problems.append("expected `order` is not ordered or unordered")
    if expected.get("match", "exact") not in ("exact", "subset"):
        problems.append("expected `match` is not exact or subset")
    problems += _check_commands(expected.get("commands"), "expected")
    problems += [f"actual {p}" for p in _keys(actual, {"commands"}, set())]
    problems += _check_commands(actual.get("commands"), "actual")
    return problems


SHAPE_CHECKS = {
    "validation": _check_validation,
    "expression": _check_expression,
    "decide": _check_decide,
}


def check_entry(entry: Entry) -> list[str]:
    """Return what is wrong with one entry, empty when nothing is."""
    problems: list[str] = []
    if not ID_PATTERN.match(entry.id) or not entry.id.startswith(f"{entry.type}-"):
        problems.append(f"id is not kebab-case beginning with `{entry.type}-`")
    if entry.section not in SECTIONS:
        problems.append(f"section {entry.section!r} is not a heading of the comparison rules")
    if not entry.reason.strip() or "\n" in entry.reason or not entry.reason.endswith("."):
        problems.append("reason is not one sentence on one line")
    return problems + SHAPE_CHECKS[entry.type](entry)


def check_corpus(files: Sequence[tuple[str, str]], minimums: Minimums = MINIMUMS) -> Counts:
    """Check every file of the corpus and its totals; raise CorpusError naming every cause."""
    if not files:
        raise CorpusError("the corpus holds no files")
    problems: list[str] = []
    first_file: dict[str, str] = {}
    by_type: Counter[str] = Counter()
    by_verdict: Counter[str] = Counter()
    for name, text in files:
        for entry in parse_file(name, text):
            problems += [f"{name}: {entry.id}: {p}" for p in check_entry(entry)]
            if entry.id in first_file:
                problems.append(
                    f"{name}: {entry.id}: duplicate id, first in {first_file[entry.id]}"
                )
            first_file.setdefault(entry.id, name)
            by_type[entry.type] += 1
            by_verdict[entry.verdict] += 1
    counts = Counts(len(files), by_type.total(), dict(by_type), dict(by_verdict))
    if counts.entries == 0:
        problems.append("the corpus holds no entries")
    if counts.entries < minimums.entries:
        problems.append(f"{counts.entries} entries, fewer than {minimums.entries}")
    problems += [
        f"{by_type[name]} {name} entries, fewer than {minimums.per_type}"
        for name in TYPES
        if by_type[name] < minimums.per_type
    ]
    if by_verdict["fail"] < minimums.fail:
        problems.append(
            f"{by_verdict['fail']} entries with verdict fail, fewer than {minimums.fail}"
        )
    if problems:
        raise CorpusError(f"{counts.describe()}:\n" + "\n".join(problems))
    return counts


def read_corpus(directory: Path) -> list[tuple[str, str]]:
    """Return the name and text of every corpus file in the directory."""
    return [(path.name, path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*"))]


def test_corpus_is_well_formed() -> None:
    counts = check_corpus(read_corpus(CORPUS_DIR))
    print(f"comparator corpus: {counts.describe()}")
    assert counts.entries >= MINIMUMS.entries


# --- Seeded violations: each must be rejected with a message that names its cause. ---------------


def _validation_entry(
    entry_id: str = "validation-seed", verdict: str = "pass"
) -> dict[str, object]:
    return {
        "id": entry_id,
        "type": "validation",
        "given": {"manifests": {"processes/main.yaml": {}}},
        "expected": {"outcome": "invalid", "diagnostics": [{"code": "PGZ001", "pointer": ""}]},
        "actual": {
            "outcome": "invalid",
            "diagnostics": [
                {"code": "PGZ001", "pointer": "", "severity": "error", "message": "Seeded."}
            ],
        },
        "verdict": verdict,
        "section": "`validation`",
        "reason": "A seeded entry.",
    }


def _expression_entry(
    entry_id: str = "expression-seed", verdict: str = "pass"
) -> dict[str, object]:
    output = {"outcome": "value", "value": 1, "type": {"type": "integer"}}
    return {
        "id": entry_id,
        "type": "expression",
        "expected": output,
        "actual": dict(output),
        "verdict": verdict,
        "section": "`expression`",
        "reason": "A seeded entry.",
    }


def _decide_entry(entry_id: str = "decide-seed", verdict: str = "pass") -> dict[str, object]:
    return {
        "id": entry_id,
        "type": "decide",
        "expected": {"commands": [{"type": "seed.command"}], "order": "ordered"},
        "actual": {"commands": [{"type": "seed.command"}]},
        "verdict": verdict,
        "section": "`decide`",
        "reason": "A seeded entry.",
    }


def _file(*entries: dict[str, object]) -> str:
    # JSON text is YAML text too, and json is typed where the YAML writer is not.
    return json.dumps({"entries": list(entries)}, indent=2)


def _check_one(entry: dict[str, object]) -> Counts:
    return check_corpus([("seed.yaml", _file(entry))], NO_MINIMUMS)


def test_seed_entries_are_accepted() -> None:
    for entry in (_validation_entry(), _expression_entry(), _decide_entry()):
        assert _check_one(entry).entries == 1


@pytest.mark.parametrize(
    "member", ["id", "type", "section", "verdict", "reason", "expected", "actual"]
)
def test_missing_member_is_rejected(member: str) -> None:
    entry = _validation_entry()
    del entry[member]
    with pytest.raises(CorpusError, match=rf"entries\.0\.{member}: Field required"):
        _check_one(entry)


def test_unknown_member_is_rejected() -> None:
    entry = _decide_entry()
    entry["note"] = "not a member of the format"
    with pytest.raises(CorpusError, match=r"entries\.0\.note: Extra inputs are not permitted"):
        _check_one(entry)


@pytest.mark.parametrize("verdict", ["error", "skip", "Pass", ""])
def test_verdict_other_than_pass_or_fail_is_rejected(verdict: str) -> None:
    entry = _expression_entry(verdict=verdict)
    with pytest.raises(CorpusError, match=r"entries\.0\.verdict: Input should be 'pass' or 'fail'"):
        _check_one(entry)


@pytest.mark.parametrize("kind", ["eval", "http", "Validation"])
def test_unknown_type_is_rejected(kind: str) -> None:
    entry = _validation_entry()
    entry["type"] = kind
    with pytest.raises(CorpusError, match=r"entries\.0\.type: Input should be 'validation'"):
        _check_one(entry)


def test_duplicate_id_within_a_file_is_rejected() -> None:
    files = [("seed.yaml", _file(_decide_entry(), _decide_entry()))]
    with pytest.raises(CorpusError, match=r"decide-seed: duplicate id, first in seed\.yaml"):
        check_corpus(files, NO_MINIMUMS)


def test_duplicate_id_across_files_is_rejected() -> None:
    files = [("a.yaml", _file(_decide_entry())), ("b.yaml", _file(_decide_entry()))]
    with pytest.raises(CorpusError, match=r"b\.yaml: decide-seed: duplicate id, first in a\.yaml"):
        check_corpus(files, NO_MINIMUMS)


def test_unknown_section_is_rejected() -> None:
    entry = _validation_entry()
    entry["section"] = "Validation"
    with pytest.raises(CorpusError, match=r"section 'Validation' is not a heading"):
        _check_one(entry)


@pytest.mark.parametrize("entry_id", ["decide-seed", "Validation-seed", "validation--seed"])
def test_id_not_of_its_type_is_rejected(entry_id: str) -> None:
    with pytest.raises(CorpusError, match=r"id is not kebab-case beginning with `validation-`"):
        _check_one(_validation_entry(entry_id))


@pytest.mark.parametrize("reason", ["", "No full stop", "Two lines.\nOf reason."])
def test_reason_not_one_sentence_is_rejected(reason: str) -> None:
    entry = _decide_entry()
    entry["reason"] = reason
    with pytest.raises(CorpusError, match=r"reason is not one sentence on one line"):
        _check_one(entry)


def test_expected_not_in_the_case_shape_is_rejected() -> None:
    validation = _validation_entry()
    validation["expected"] = {"outcome": "invalid", "diagnostics": []}
    with pytest.raises(CorpusError, match=r"must begin with a possible error"):
        _check_one(validation)
    expression = _expression_entry()
    expression["expected"] = {"outcome": "value", "type": {"type": "integer"}}
    with pytest.raises(CorpusError, match=r"expected lacks `value`"):
        _check_one(expression)
    decide = _decide_entry()
    decide["expected"] = {"commands": []}
    with pytest.raises(CorpusError, match=r"expected lacks `order`"):
        _check_one(decide)


def test_actual_not_in_the_result_shape_is_rejected() -> None:
    expression = _expression_entry()
    expression["actual"] = {"outcome": "type-error"}
    with pytest.raises(CorpusError, match=r"actual lacks `code`"):
        _check_one(expression)
    decide = _decide_entry()
    decide["actual"] = {"commands": [{"step": "first"}]}
    with pytest.raises(CorpusError, match=r"a command of actual lacks a non-empty string `type`"):
        _check_one(decide)


def test_validation_without_manifests_is_rejected() -> None:
    entry = _validation_entry()
    del entry["given"]
    with pytest.raises(CorpusError, match=r"needs `given.manifests`"):
        _check_one(entry)


def test_source_required_with_several_manifests() -> None:
    entry = _validation_entry()
    entry["given"] = {"manifests": {"a.yaml": {}, "b.yaml": {}}}
    with pytest.raises(CorpusError, match=r"lacks `source` with several documents"):
        _check_one(entry)


def test_value_that_is_not_json_is_rejected() -> None:
    text = _file(_expression_entry()).replace('"value": 1', '"value": 2026-01-01')
    with pytest.raises(CorpusError, match=r"entries\.0\.expected\.value"):
        check_corpus([("seed.yaml", text)], NO_MINIMUMS)


def test_unreadable_yaml_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"seed\.yaml: not readable as YAML"):
        check_corpus([("seed.yaml", "entries: [")], NO_MINIMUMS)


def test_empty_corpus_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"the corpus holds no files"):
        check_corpus([], NO_MINIMUMS)


@pytest.mark.parametrize("text", ["entries: []\n", ""])
def test_empty_file_is_rejected(text: str) -> None:
    with pytest.raises(CorpusError, match=r"seed\.yaml: "):
        check_corpus([("seed.yaml", text)], NO_MINIMUMS)


def test_missing_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(CorpusError, match=r"the corpus holds no files"):
        check_corpus(read_corpus(tmp_path / "absent"))


def _corpus(per_type: int, fail_per_type: int) -> list[tuple[str, str]]:
    makers = (_validation_entry, _expression_entry, _decide_entry)
    return [
        (
            f"{name}.yaml",
            _file(
                *(
                    make(f"{name}-seed-{index}", "fail" if index < fail_per_type else "pass")
                    for index in range(per_type)
                )
            ),
        )
        for name, make in zip(TYPES, makers, strict=True)
    ]


def test_corpus_at_the_minimums_is_accepted() -> None:
    counts = check_corpus(_corpus(per_type=20, fail_per_type=9))
    assert (counts.entries, counts.by_verdict["fail"]) == (60, 27)


def test_too_few_entries_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"57 entries, fewer than 60"):
        check_corpus(_corpus(per_type=19, fail_per_type=9))


def test_too_few_fail_verdicts_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"24 entries with verdict fail, fewer than 25"):
        check_corpus(_corpus(per_type=20, fail_per_type=8))


def test_too_few_entries_of_one_type_are_rejected() -> None:
    files = _corpus(per_type=30, fail_per_type=10)
    files[1] = (
        "expression.yaml",
        _file(*(_expression_entry(f"expression-seed-{i}") for i in range(14))),
    )
    with pytest.raises(CorpusError, match=r"14 expression entries, fewer than 15"):
        check_corpus(files)


def test_duplicate_expected_diagnostics_are_rejected() -> None:
    entry = _validation_entry()
    entry["expected"] = {
        "outcome": "invalid",
        "diagnostics": [
            {"code": "PGZ001", "pointer": ""},
            {"code": "PGZ001", "pointer": "", "source": "processes/main.yaml"},
        ],
    }
    with pytest.raises(
        CorpusError, match=r"two expected diagnostics share code, pointer and source"
    ):
        _check_one(entry)


def test_expected_error_with_outcome_valid_is_rejected() -> None:
    entry = _validation_entry()
    entry["expected"] = {
        "outcome": "valid",
        "diagnostics": [
            {"code": "PGZ001", "pointer": "", "severity": "error", "message": "Seeded."}
        ],
    }
    with pytest.raises(CorpusError, match=r"an expected error contradicts the outcome valid"):
        _check_one(entry)


def test_actual_with_several_error_diagnostics() -> None:
    entry = _expression_entry()
    entry["expected"] = {"outcome": "type-error", "code": "PGZ101"}
    entry["actual"] = {"outcome": "type-error", "diagnostics": [{"code": "PGZ101"}]}
    assert _check_one(entry).entries == 1
    entry["actual"] = {"outcome": "type-error", "diagnostics": []}
    with pytest.raises(CorpusError, match=r"actual `diagnostics` is empty"):
        _check_one(entry)
    entry["actual"] = {"outcome": "type-error", "diagnostics": [{"pointer": ""}]}
    with pytest.raises(CorpusError, match=r"a diagnostic of actual lacks a string `code`"):
        _check_one(entry)
    entry["actual"] = {"outcome": "type-error", "code": "PGZ101", "diagnostics": []}
    with pytest.raises(CorpusError, match=r"actual has unknown `code`"):
        _check_one(entry)


@pytest.mark.parametrize(
    "diagnostics",
    [
        {"code": "PGZ001"},
        [{"code": "PGZ001", "pointer": "", "message": "No severity."}],
        [{"code": "PGZ001", "pointer": "", "severity": "ERROR", "message": "Upper case."}],
        [{"code": "pgz001", "pointer": "", "severity": "error", "message": "Lower case."}],
        [{"code": "PGZ001", "pointer": "a", "severity": "error", "message": "No slash."}],
        [{"code": "PGZ001", "pointer": "", "severity": "error"}],
        [{"code": "PGZ001", "pointer": "", "severity": "error", "message": "M.", "fix": "x"}],
        [{"code": "PGZ001", "pointer": "", "severity": "error", "message": "M.", "hint": "x"}],
    ],
)
def test_malformed_reported_diagnostic_only_with_verdict_fail(diagnostics: object) -> None:
    entry = _validation_entry(verdict="fail")
    entry["actual"] = {"outcome": "invalid", "diagnostics": diagnostics}
    assert _check_one(entry).entries == 1
    entry["verdict"] = "pass"
    with pytest.raises(CorpusError, match=r"malformed reported diagnostic can only have"):
        _check_one(entry)


def test_source_may_name_a_given_file() -> None:
    entry = _validation_entry()
    entry["given"] = {"manifests": {"a.yaml": {}}, "files": {"notes.txt": "text"}}
    entry["expected"] = {
        "outcome": "invalid",
        "diagnostics": [{"code": "PGZ001", "pointer": "", "source": "notes.txt"}],
    }
    entry["actual"] = {
        "outcome": "invalid",
        "diagnostics": [
            {"code": "PGZ001", "pointer": "", "severity": "error", "message": "M.", "source": "b"}
        ],
    }
    with pytest.raises(CorpusError, match=r"reported source 'b' is not a given manifest or file"):
        _check_one(entry)
    entry["expected"] = {"outcome": "invalid", "diagnostics": [{"code": "PGZ001", "pointer": ""}]}
    with pytest.raises(CorpusError, match=r"lacks `source` with several documents"):
        _check_one(entry)
