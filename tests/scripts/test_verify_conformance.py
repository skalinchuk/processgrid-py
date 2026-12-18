"""`scripts/verify.sh conformance` requires every case of the suite, however it is called.

The check runs in a scratch repository that holds the scripts and the conformance directory of this
one and pins a release made here: without arguments, as in the run of every check, the check
fetches that release through ``conformance/check.sh``; with a directory and a file it runs the
suite of the one and writes its result to the other, as ``conformance/check.sh`` calls it.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from tests.scripts.test_conformance_runner import (
    AGENT,
    EXPECT_PENDING,
    case,
    make_spec,
    selftests,
    write_case,
)

from processgrid.core._json import JsonObject

ROOT = Path(__file__).resolve().parents[2]
UV = '#!/bin/sh\n[ "$1 $2 $3" = "run --locked --quiet" ] || exit 64\nshift 3\nexec "$@"\n'
"""A stand-in that runs a tool of the environment of this session, without a project to lock."""

PASSING = case("validation-agent", {"manifests": {"a.yaml": AGENT}}, {"outcome": "valid"})
LANGUAGE: JsonObject = {"language": "jq", "expression": "1"}
ONE: JsonObject = {"outcome": "value", "value": 1, "type": {"type": "integer"}}
NOT_PASSING: dict[str, JsonObject] = {
    "fail": case("validation-other", {"manifests": {"a.yaml": AGENT}}, EXPECT_PENDING),
    "skip": case("expression-other", LANGUAGE, ONE),
    "error": {**case("decide-other", {}, {}), "formatVersion": 2},
}
"""A case with each outcome that is not a pass."""


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A scratch repository, and beside it ``spec``, a release with one case, which passes."""
    root = tmp_path / "repository"
    ignored = shutil.ignore_patterns("__pycache__", "test_*")
    for name in ("scripts", "conformance"):
        shutil.copytree(ROOT / name, root / name, ignore=ignored)
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text(UV, encoding="utf-8")
    uv.chmod(0o755)
    spec = make_spec(tmp_path)
    for selftest in selftests():
        write_case(spec, selftest, "selftest")
    write_case(spec, PASSING)
    listed(root, str(PASSING["id"]))
    return root


def listed(root: Path, *ids: str) -> None:
    """Write the list of the cases that pass."""
    lines = "".join(f"{each}\n" for each in ("# A comment.", *ids))
    (root / "conformance" / "passing.txt").write_text(lines, encoding="utf-8")


def verify(root: Path, *arguments: str) -> tuple[int, str]:
    """Run the check in ``root``; return its exit code and what it printed."""
    paths = [str(root.parent / "bin"), str(Path(sys.executable).parent), os.environ["PATH"]]
    environment = {**os.environ, "PATH": os.pathsep.join(paths)}
    environment.pop("GITHUB_ACTIONS", None)
    environment["PROCESSGRID_SPEC_ARCHIVE"] = str(root.parent / "spec.tar.gz")
    done = subprocess.run(
        ["scripts/verify.sh", "conformance", *arguments],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def pin(root: Path) -> None:
    """Archive the release beside ``root`` and pin it there."""
    archive = root.parent / "spec.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(root.parent / "spec", arcname="processgrid-spec-0.2.0")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (root / "conformance" / "spec-release.txt").write_text(
        f"version=0.2.0\nurl=file://{archive}\nsha256={digest}\n", encoding="utf-8"
    )


def arguments(root: Path, *, pinned: bool) -> tuple[str, ...]:
    """Return the arguments of one way to call the check, with the release ready for it."""
    if pinned:
        pin(root)
        return ()
    return str(root.parent / "spec"), str(root.parent / "result.json")


WAYS = pytest.mark.parametrize("pinned", [True, False], ids=["pinned release", "named directory"])


@WAYS
def test_a_suite_whose_every_case_passes_passes(repository: Path, *, pinned: bool) -> None:
    status, out = verify(repository, *arguments(repository, pinned=pinned))
    assert status == 0, out
    assert "1 cases (validation 1, expression 0, decide 0): pass 1, fail 0, skip 0, error 0" in out
    assert "conformance: OK (1/1 passed, specification 0.2.0)" in out
    assert out.splitlines()[-1] == "conformance: PASS"
    kept = repository / "reports" / "conformance-suite-result.json"
    assert (kept if pinned else repository.parent / "result.json").is_file()


@WAYS
@pytest.mark.parametrize("outcome", NOT_PASSING)
def test_a_suite_with_one_other_outcome_fails(
    repository: Path, outcome: str, *, pinned: bool
) -> None:
    other = NOT_PASSING[outcome]
    write_case(repository.parent / "spec", other)
    status, out = verify(repository, *arguments(repository, pinned=pinned))
    assert status == 1, out
    assert f"{outcome} 1" in out
    assert f"case {other['id']}: {outcome}" in out
    assert "conformance: FAIL (1/2 passed; 100 % of the suite is required)" in out
    assert out.splitlines()[-1] == "conformance: FAIL"


@WAYS
def test_a_suite_without_a_case_fails(repository: Path, *, pinned: bool) -> None:
    shutil.rmtree(repository.parent / "spec" / "conformance" / "cases" / "validation")
    status, out = verify(repository, *arguments(repository, pinned=pinned))
    assert status == 1, out
    assert "the suite has no case" in out


@WAYS
def test_a_suite_that_has_lost_a_case_fails(repository: Path, *, pinned: bool) -> None:
    """The cases that are left pass, and the missing one is named."""
    listed(repository, str(PASSING["id"]), "decide-lost")
    status, out = verify(repository, *arguments(repository, pinned=pinned))
    assert status == 1, out
    assert "case decide-lost, listed in conformance/passing.txt, is not in the suite" in out
    assert out.splitlines()[-1] == "conformance: FAIL"


@pytest.mark.parametrize("there", [True, False])
def test_a_list_without_a_case_fails(repository: Path, *, there: bool) -> None:
    listed(repository)
    if not there:
        (repository / "conformance" / "passing.txt").unlink()
    status, out = verify(repository, *arguments(repository, pinned=False))
    assert status == 1, out
    assert ("names no case" if there else "cannot read the list of cases") in out


def test_a_release_that_cannot_be_fetched_fails(repository: Path) -> None:
    status, out = verify(repository)
    assert status == 1, out
    assert "spec.tar.gz, which is not a file" in out
    assert "conformance: FAIL" in out.splitlines()


def test_a_directory_without_a_result_file_is_refused(repository: Path) -> None:
    status, out = verify(repository, str(repository.parent / "spec"))
    assert status == 1, out
    assert "usage: scripts/verify.sh conformance [<spec-dir> <result-file>]" in out
