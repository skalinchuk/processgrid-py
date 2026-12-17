"""The files of the pinned specification release, from the archive that a variable names."""

import os
import tarfile
from pathlib import Path

import pytest

from processgrid import _spec

ENVIRONMENT = "PROCESSGRID_SPEC_ARCHIVE"


def unpack(below: str, directory: Path) -> Path:
    """Write the files of the release that lie below ``below`` to ``directory``."""
    named = os.environ.get(ENVIRONMENT)
    if not named:
        pytest.fail(f"{ENVIRONMENT} names no specification archive; set it to the pinned release")
    top = f"processgrid-spec-{_spec.spec_version()}/{below}/"
    with tarfile.open(named, "r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name.startswith(top):
                extracted = archive.extractfile(member)
                assert extracted is not None
                target = directory / member.name.removeprefix(top)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(extracted.read())
    return directory
