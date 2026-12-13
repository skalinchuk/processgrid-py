"""The expression cases under ``cases/`` are the pinned release's, unchanged.

The checker and evaluator tests read these copies so that they run without the release archive.
When ``PROCESSGRID_SPEC_ARCHIVE`` names the archive, this test checks that every expression case of
the release is copied and that no copy differs from it or is missing from it.
"""

import os
import tarfile
from pathlib import Path

import pytest

CASES = Path(__file__).parent / "cases"
PREFIX = "expression-"
EXPECTED_CASES = 344


def released_cases(archive: str) -> dict[str, bytes]:
    released: dict[str, bytes] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            name = member.name.rsplit("/", 1)[-1]
            if "/conformance/cases/" in member.name and name.startswith(PREFIX):
                extracted = tar.extractfile(member)
                assert extracted is not None
                released[name] = extracted.read()
    return released


def test_the_copies_are_counted() -> None:
    assert len(list(CASES.glob("*.yaml"))) == EXPECTED_CASES


def test_the_copies_are_the_release() -> None:
    archive = os.environ.get("PROCESSGRID_SPEC_ARCHIVE")
    if not archive:
        pytest.skip("PROCESSGRID_SPEC_ARCHIVE names no archive of the release")
    released = released_cases(archive)
    copied = {path.name: path.read_bytes() for path in CASES.glob("*.yaml")}
    assert len(released) == EXPECTED_CASES
    assert sorted(set(released) ^ set(copied)) == []
    assert sorted(name for name in released if copied[name] != released[name]) == []
