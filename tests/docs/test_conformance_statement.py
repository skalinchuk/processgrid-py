"""The conformance statement of the README is what the conformance check finds.

The statement, between ``<!-- conformance -->`` and ``<!-- /conformance -->``, names the version
of the specification, the digest of its release archive and how many cases of its suite pass. The
version and the digest must be those of ``conformance/spec-release.txt``; the counts must be those
that the conformance runner reports for the archive that ``PROCESSGRID_SPEC_ARCHIVE`` names (the
pinned release, whose digest is checked first). Without that variable the test fails, as the other
tests that need the release do.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENT = "PROCESSGRID_SPEC_ARCHIVE"
_STATEMENT = re.compile(r"<!-- conformance -->\n(?P<body>.*?)<!-- /conformance -->", re.DOTALL)
_VERSION = re.compile(r"Specification: `processgrid-spec` (?P<version>\S+)\.\n")
_DIGEST = re.compile(r"Release archive: `sha256:(?P<digest>[0-9a-f]{64})`\.\n")
_CASES = re.compile(
    r"Conformance suite: (?P<passed>\d+) of (?P<cases>\d+) cases pass \((?P<share>\d+) %\)\.\n"
)


@dataclass(frozen=True, slots=True)
class Statement:
    """What the README states."""

    version: str
    digest: str
    passed: int
    cases: int
    share: int


def statement(text: str) -> Statement:
    """Return the conformance statement of ``text``; ``ValueError`` when it cannot be read."""
    found = _STATEMENT.search(text)
    if found is None:
        raise ValueError("no conformance statement between its markers")
    body = found["body"]
    version, digest, cases = _VERSION.search(body), _DIGEST.search(body), _CASES.search(body)
    if version is None or digest is None or cases is None:
        raise ValueError(f"the statement lacks its version, digest or cases: {body!r}")
    return Statement(
        version["version"],
        digest["digest"],
        int(cases["passed"]),
        int(cases["cases"]),
        int(cases["share"]),
    )


def pinned() -> dict[str, str]:
    """Return the values of ``conformance/spec-release.txt``."""
    values: dict[str, str] = {}
    for line in (ROOT / "conformance" / "spec-release.txt").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            values[name] = value
    return values


def problems(stated: Statement, release: dict[str, str], totals: dict[str, int]) -> list[str]:
    """Return how ``stated`` differs from the pinned release and the totals of a run."""
    found: list[str] = []
    if stated.version != release["version"]:
        found.append(f"version {stated.version}, pinned {release['version']}")
    if stated.digest != release["sha256"]:
        found.append(f"digest {stated.digest}, pinned {release['sha256']}")
    if totals["cases"] == 0:
        found.append("the run counted no case")
    if (stated.passed, stated.cases) != (totals["pass"], totals["cases"]):
        found.append(
            f"{stated.passed} of {stated.cases} stated, {totals['pass']} of {totals['cases']} found"
        )
    share = (100 * totals["pass"]) // totals["cases"] if totals["cases"] else 0
    if stated.share != share:
        found.append(f"{stated.share} % stated, {share} % found")
    return found


def _run_suite(archive: Path, directory: Path) -> dict[str, int]:
    """Run the conformance runner on the release in ``archive`` and return its totals."""
    with tarfile.open(archive, "r:gz") as opened:
        opened.extractall(directory, filter="data")
    [spec] = list(directory.iterdir())
    result = directory / "result.json"
    completed = subprocess.run(  # noqa: S603 - the runner of this repository
        [sys.executable, str(ROOT / "scripts" / "conformance_runner.py"), str(spec), str(result)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.is_file(), completed.stdout + completed.stderr
    totals = json.loads(result.read_text())["totals"]
    return {name: int(value) for name, value in totals.items()}


def test_the_readme_states_what_the_suite_finds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    named = os.environ.get(ENVIRONMENT)
    if not named:
        pytest.fail(f"{ENVIRONMENT} names no specification archive; set it to the pinned release")
    release = pinned()
    archive = Path(named)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == release["sha256"], (
        f"{archive} is not the pinned release"
    )
    stated = statement((ROOT / "README.md").read_text(encoding="utf-8"))
    totals = _run_suite(archive, tmp_path)
    with capsys.disabled():
        print(f"\nconformance: {totals['pass']} of {totals['cases']} cases pass; README {stated}")
    assert not problems(stated, release, totals)


RIGHT = Statement("0.2.0", "a" * 64, 10, 10, 100)
RELEASE = {"version": "0.2.0", "sha256": "a" * 64}
TOTALS = {"cases": 10, "pass": 10}


def test_a_right_statement_has_no_problem() -> None:
    assert problems(RIGHT, RELEASE, TOTALS) == []


@pytest.mark.parametrize(
    ("stated", "totals", "problem"),
    [
        (Statement("0.1.0", "a" * 64, 10, 10, 100), TOTALS, "version 0.1.0, pinned 0.2.0"),
        (Statement("0.2.0", "b" * 64, 10, 10, 100), TOTALS, "pinned"),
        (RIGHT, {"cases": 11, "pass": 10}, "10 of 10 stated, 10 of 11 found"),
        (RIGHT, {"cases": 10, "pass": 9}, "10 of 10 stated, 9 of 10 found"),
        (Statement("0.2.0", "a" * 64, 10, 10, 99), TOTALS, "99 % stated, 100 % found"),
        (RIGHT, {"cases": 0, "pass": 0}, "the run counted no case"),
    ],
)
def test_a_wrong_statement_is_found(
    stated: Statement, totals: dict[str, int], problem: str
) -> None:
    assert any(problem in found for found in problems(stated, RELEASE, totals))


def test_the_statement_is_read() -> None:
    text = (
        "<!-- conformance -->\n- Specification: `processgrid-spec` 0.2.0.\n"
        f"- Release archive: `sha256:{'a' * 64}`.\n"
        "- Conformance suite: 10 of 10 cases pass (100 %).\n<!-- /conformance -->\n"
    )
    assert statement(text) == RIGHT


@pytest.mark.parametrize(
    "text",
    [
        "no statement",
        "<!-- conformance -->\n- Specification: `processgrid-spec` 0.2.0.\n<!-- /conformance -->",
    ],
)
def test_a_statement_that_cannot_be_read_fails(text: str) -> None:
    with pytest.raises(ValueError, match="statement"):
        statement(text)
