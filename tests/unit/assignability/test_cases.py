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
from tests.unit.assignability.witnesses import check_witnesses

from processgrid.core._json import JsonValue
from processgrid.core.documents import Parsed, read_yaml
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable, NotAssignable

CASES = Path(__file__).parent / "cases"
PREFIX = "validation-assignability-"
EXPECTED_CASES = 253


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
    print(f"assignability cases: {EXPECTED_CASES}, all decided")


@pytest.mark.parametrize("case", CASES_READ, ids=[case.id[len(PREFIX) :] for case in CASES_READ])
def test_the_case_gets_the_specified_answer(case: Case) -> None:
    verdict = assignable(Type(case.source), Type(case.target))
    if case.assignable:
        assert verdict == Assignable(), verdict
    else:
        assert isinstance(verdict, NotAssignable), verdict


def test_every_counterexample_of_a_case_is_one() -> None:
    pairs = {case.id: (case.source, case.target) for case in CASES_READ}
    checked = check_witnesses(pairs)
    print(f"assignability cases: {checked} counterexamples validated against both positions")
    assert checked > 0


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
