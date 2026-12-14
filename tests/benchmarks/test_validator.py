"""Benchmark of static validation, gated by ``scripts/verify.sh benchmark`` like the others.

The world validated is the specification's worked example: the package ``sample-reception`` and
the package ``lab-records`` it depends on, every file of both as it is in the pinned release, read
from the archive that ``PROCESSGRID_SPEC_ARCHIVE`` names. The benchmark fails without it, as it
fails on an archive without the packages. Every rule runs that needs only the manifests and the
files of the packages, and none reports a diagnostic.

One validation takes far longer than a round of the other benchmarks, so it is measured over
fewer rounds; the gate takes the fastest round all the same.
"""

import os
import tarfile

import pytest
from tests.benchmarks.test_benchmarks import Benchmark

from processgrid import _spec
from processgrid.core.validator import World, validate

ROUNDS = 20
WARMUP_ROUNDS = 2
ENVIRONMENT = "PROCESSGRID_SPEC_ARCHIVE"
PACKAGES = ("sample-reception", "lab-records")
DOCUMENTS = 19
"""The documents of manifests of the two packages: descriptors, manifests and the evaluation's."""


@pytest.fixture(scope="module")
def worked_example() -> World:
    named = os.environ.get(ENVIRONMENT)
    if not named:
        pytest.fail(f"{ENVIRONMENT} names no specification archive; set it to the pinned release")
    top = f"processgrid-spec-{_spec.spec_version()}/examples/packages/"
    packages: dict[str, dict[str, bytes]] = {name: {} for name in PACKAGES}
    with tarfile.open(named, "r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name.startswith(top):
                package, _, relative = member.name[len(top) :].partition("/")
                extracted = archive.extractfile(member)
                if package in packages and extracted is not None:
                    packages[package][relative] = extracted.read()
    empty = [name for name, files in packages.items() if not files]
    if empty:
        pytest.fail(f"the archive holds no files of the packages {empty}: not the pinned release")
    return World.from_packages(packages)


def test_static_validation_of_the_worked_example(
    benchmark: Benchmark, worked_example: World
) -> None:
    assert len(worked_example.documents) == DOCUMENTS
    schemas = _spec.schema_set()
    result = benchmark.pedantic(
        lambda: validate(worked_example, schemas), rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS
    )
    assert result == []
