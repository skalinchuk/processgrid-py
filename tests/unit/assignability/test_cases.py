"""The assignability cases of the pinned specification's conformance suite.

Each case puts one pair of schemas on an edge: the input type of the agent is the source, the input
type of its input guardrail is the target, and the case expects ``PGV021`` exactly when the source
is not assignable. The case files under ``cases/`` are copied unchanged from the release; when
``PROCESSGRID_SPEC_ARCHIVE`` names its archive, a test checks that they are still the same.
"""

import os
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from processgrid.core._json import JsonValue
from processgrid.core.documents import Parsed, read_yaml
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable, NotAssignable

CASES = Path(__file__).parent / "cases"
PREFIX = "validation-assignability-"
EXPECTED_CASES = 251

# The cases whose answer needs the inclusion of the languages of patterns, or the matching of a
# value against a pattern: until both are implemented, each answers "not decided".
WAITING_FOR_PATTERNS = frozenset(
    f"{PREFIX}{name}"
    for name in (
        "formats-date-into-date-with-pattern",
        "formats-date-time-into-zulu-date-time",
        "formats-date-with-pattern-into-date",
        "formats-duration-into-string-with-p",
        "formats-zulu-date-time-into-date-time",
        "maps-key-pattern-into-wider-key-pattern",
        "maps-key-pattern-with-length-into-key-pattern",
        "maps-map-key-pattern-into-plain-map",
        "maps-map-with-excluded-key-into-open-record",
        "maps-plain-map-into-key-pattern",
        "maps-record-into-map-wrong-key",
        "patterns-alternation-into-class",
        "patterns-alternation-into-one-option",
        "patterns-anchored-into-unanchored",
        "patterns-bounded-repeat-into-plus",
        "patterns-currency-code-into-upper-case",
        "patterns-digit-escape-into-class",
        "patterns-dot-excludes-newline",
        "patterns-kebab-case-into-lower-case",
        "patterns-length-into-pattern",
        "patterns-lower-case-into-kebab-case",
        "patterns-negated-class-fails",
        "patterns-negated-class",
        "patterns-pattern-and-length-together",
        "patterns-pattern-into-length",
        "patterns-pattern-into-narrower-class",
        "patterns-pattern-into-plain-string",
        "patterns-pattern-into-same",
        "patterns-pattern-into-shorter-length",
        "patterns-pattern-into-wider-class",
        "patterns-plain-string-into-pattern",
        "patterns-plus-into-bounded-repeat",
        "patterns-space-escape-is-ascii",
        "patterns-string-into-dot-star",
        "patterns-string-into-unanchored-dot-star",
        "patterns-unanchored-into-anchored",
        "patterns-unanchored-into-unanchored",
        "patterns-unicode-literal",
        "patterns-word-escape-into-class",
        "strings-enum-into-string-with-pattern-fails",
        "strings-enum-into-string-with-pattern",
    )
)


@dataclass(frozen=True)
class Case:
    """One case: its id, the two schemas, and whether the source is assignable to the target."""

    id: str
    source: JsonValue
    target: JsonValue
    assignable: bool


def _member(value: JsonValue, *path: str) -> JsonValue:
    for name in path:
        assert isinstance(value, dict), f"no {name!r} in {path}"
        value = value[name]
    return value


def read_case(data: bytes, source: str) -> Case:
    """Read a case file into its pair of schemas and its expected answer."""
    reading = read_yaml(data, source=source)
    assert isinstance(reading, Parsed), reading
    case = reading.value
    manifests = _member(case, "given", "manifests")
    assert isinstance(manifests, dict)
    assert sorted(manifests) == ["agents/check-value.yaml", "skills/screen-value.yaml"]
    outcome = _member(case, "expect", "outcome")
    assert outcome in ("valid", "invalid")
    if outcome == "invalid":
        diagnostics = _member(case, "expect", "diagnostics")
        assert isinstance(diagnostics, list)
        assert [_member(d, "code") for d in diagnostics] == ["PGV021"]
    identifier = _member(case, "id")
    assert isinstance(identifier, str)
    return Case(
        identifier,
        _member(manifests, "agents/check-value.yaml", "spec", "input"),
        _member(manifests, "skills/screen-value.yaml", "spec", "input"),
        outcome == "valid",
    )


def all_cases() -> list[Case]:
    """Every case of the copy, in the order of their ids."""
    paths = sorted(CASES.glob(f"{PREFIX}*.yaml"))
    return [read_case(path.read_bytes(), path.name) for path in paths]


CASES_READ = all_cases()


def test_every_case_is_read() -> None:
    ids = [case.id for case in CASES_READ]
    assert len(ids) == EXPECTED_CASES
    assert len(set(ids)) == EXPECTED_CASES
    assert set(ids) >= WAITING_FOR_PATTERNS
    decided = EXPECTED_CASES - len(WAITING_FOR_PATTERNS)
    print(
        f"assignability cases: {EXPECTED_CASES}, decided {decided}, "
        f"waiting for pattern inclusion {len(WAITING_FOR_PATTERNS)}"
    )


@pytest.mark.parametrize("case", CASES_READ, ids=[case.id[len(PREFIX) :] for case in CASES_READ])
def test_the_case_gets_the_specified_answer(case: Case) -> None:
    verdict = assignable(Type(case.source), Type(case.target))
    if case.id in WAITING_FOR_PATTERNS:
        assert isinstance(verdict, NotAssignable), verdict
        assert verdict.reason.startswith("not decided"), verdict
        assert "pattern" in verdict.reason, verdict
    elif case.assignable:
        assert verdict == Assignable(), verdict
    else:
        assert isinstance(verdict, NotAssignable), verdict
        assert not (verdict.reason.startswith("not decided") and "pattern" in verdict.reason)


def test_the_copy_is_the_release() -> None:
    archive = os.environ.get("PROCESSGRID_SPEC_ARCHIVE")
    if not archive:
        pytest.skip("PROCESSGRID_SPEC_ARCHIVE names no archive of the release")
    released: dict[str, bytes] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            name = member.name.rsplit("/", 1)[-1]
            if "/conformance/cases/" in member.name and name.startswith(PREFIX):
                extracted = tar.extractfile(member)
                assert extracted is not None
                released[name] = extracted.read()
    copied = {path.name: path.read_bytes() for path in CASES.glob(f"{PREFIX}*.yaml")}
    assert len(released) == EXPECTED_CASES
    assert copied == released
