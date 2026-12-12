"""Vendor the data of the pinned specification release that the engine reads at run time.

Usage::

    vendor_spec.py [ARCHIVE] --sha256 HEX    write src/processgrid/_spec/ from the release archive
    vendor_spec.py [ARCHIVE] --check         compare src/processgrid/_spec/ with the archive

``ARCHIVE`` is the release archive of the specification (``processgrid-spec-<version>.tar.gz``);
without it, the environment variable ``PROCESSGRID_SPEC_ARCHIVE`` names it. The archive must have
the SHA-256 of the pin: ``--sha256`` when writing, which pins it; the digest recorded in
``MANIFEST.json`` when checking.

The vendored files are every file under ``schemas/`` except its Markdown, and every file that
``schemas/index.json`` names (the meta-schema of the type profile, the schemas of conformance
cases and results). Test data, such as examples and conformance cases, stays out.
``MANIFEST.json`` records the version of the specification, the digest of the archive and the
SHA-256 of every vendored file. ``--check`` fails when a vendored file is missing, extra or differs,
and prints what it counted.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from processgrid.core.documents import Parsed, read_json

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "src" / "processgrid" / "_spec"
MANIFEST = "MANIFEST.json"
INDEX = "schemas/index.json"
ENVIRONMENT = "PROCESSGRID_SPEC_ARCHIVE"
# Files of the target directory that are not vendored data: the loader and caches.
OWN = frozenset({"__init__.py"})
_TOP = re.compile(r"processgrid-spec-(?P<version>[0-9A-Za-z.+-]+)")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class VendorError(Exception):
    """The archive or the vendored data cannot be used; the message says why."""


@dataclass(frozen=True)
class Release:
    """What the archive gives: the version and the files to vendor, by path."""

    version: str
    sha256: str
    files: dict[str, bytes]


def sha256(data: bytes) -> str:
    """Return the SHA-256 of ``data`` in lower-case hexadecimal."""
    return hashlib.sha256(data).hexdigest()


def archive_path(argument: str | None) -> Path:
    """Return the archive named by ``argument`` or the environment; fail when there is none."""
    named = argument or os.environ.get(ENVIRONMENT, "")
    if not named:
        raise VendorError(f"no archive: name it as an argument or in {ENVIRONMENT}")
    path = Path(named)
    if not path.is_file():
        raise VendorError(f"missing archive: {path}")
    return path


def _members(archive: tarfile.TarFile) -> tuple[str, dict[str, bytes]]:
    """Return the top directory of the archive and the bytes of each regular file, by path."""
    files: dict[str, bytes] = {}
    tops: set[str] = set()
    for member in archive.getmembers():
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts:
            raise VendorError(f"unsafe path in the archive: {member.name}")
        tops.add(path.parts[0])
        if member.issym() or member.islnk():
            raise VendorError(f"link in the archive: {member.name}")
        if member.isfile() and len(path.parts) > 1:
            stream = archive.extractfile(member)
            if stream is None:  # pragma: no cover - a regular file always has content
                raise VendorError(f"unreadable member: {member.name}")
            files[PurePosixPath(*path.parts[1:]).as_posix()] = stream.read()
    if len(tops) != 1:
        raise VendorError(f"the archive has {len(tops)} top directories, not one")
    return tops.pop(), files


def read_release(archive_path: Path, pin: str) -> Release:
    """Return the release in ``archive_path``, which must have the SHA-256 ``pin``."""
    data = archive_path.read_bytes()
    if not data:
        raise VendorError(f"empty archive: {archive_path}")
    digest = sha256(data)
    if digest != pin:
        raise VendorError(f"the archive has the SHA-256 {digest}, not the pinned {pin}")
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            top, members = _members(archive)
    except tarfile.TarError as problem:
        raise VendorError(f"not a release archive: {problem}") from problem
    match = _TOP.fullmatch(top)
    if match is None:
        raise VendorError(f"the archive's top directory {top!r} is not processgrid-spec-<version>")
    return Release(match["version"], digest, select(members))


def select(members: dict[str, bytes]) -> dict[str, bytes]:
    """Return the files to vendor among the files of a release, by path from its root."""
    if INDEX not in members:
        raise VendorError(f"the archive has no {INDEX}")
    reading = read_json(members[INDEX], source=INDEX)
    if not isinstance(reading, Parsed):
        raise VendorError(f"{INDEX} is not JSON: {reading.diagnostics[0].message}")
    index = reading.value
    if not isinstance(index, dict) or not all(isinstance(p, str) for p in index.values()):
        raise VendorError(f"{INDEX} does not map schema names to paths")
    if not index:
        raise VendorError(f"{INDEX} names no schema: there is nothing to vendor")
    chosen = {
        path: data
        for path, data in members.items()
        if path.startswith("schemas/") and not path.endswith(".md")
    }
    for path in sorted({str(p) for p in index.values()}):
        if path not in members:
            raise VendorError(f"{INDEX} names {path}, which the archive does not hold")
        chosen[path] = members[path]
    return dict(sorted(chosen.items()))


def manifest_bytes(release: Release) -> bytes:
    """Return the bytes of ``MANIFEST.json`` for ``release``."""
    manifest = {
        "specVersion": release.version,
        "archiveSha256": release.sha256,
        "files": {path: sha256(data) for path, data in release.files.items()},
    }
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()


def expected_files(release: Release) -> dict[str, bytes]:
    """Return every file the target directory must hold besides its own, by relative path."""
    return {**release.files, MANIFEST: manifest_bytes(release)}


def vendored_files(target: Path) -> dict[str, bytes]:
    """Return the vendored files in ``target``, by relative path, leaving out its own files."""
    if not target.is_dir():
        return {}
    files: dict[str, bytes] = {}
    for path in sorted(target.rglob("*")):
        relative = path.relative_to(target).as_posix()
        if path.is_file() and relative not in OWN and "__pycache__" not in path.parts:
            files[relative] = path.read_bytes()
    return files


def pinned(target: Path) -> str:
    """Return the archive digest recorded in the vendored ``MANIFEST.json``."""
    path = target / MANIFEST
    if not path.is_file():
        raise VendorError(f"nothing is vendored: {path} is missing")
    try:
        digest = json.loads(path.read_bytes())["archiveSha256"]
    except (ValueError, KeyError, TypeError) as problem:
        raise VendorError(f"{path} does not record the archive's digest: {problem}") from problem
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise VendorError(f"{path} records no SHA-256 of the archive")
    return digest


def check(release: Release, target: Path) -> list[str]:
    """Return the differences between ``target`` and what ``release`` gives, one line each."""
    want = expected_files(release)
    have = vendored_files(target)
    problems = [f"missing: {path}" for path in sorted(want.keys() - have.keys())]
    problems += [f"not from the release: {path}" for path in sorted(have.keys() - want.keys())]
    problems += [
        f"differs from the release: {path}"
        for path in sorted(want.keys() & have.keys())
        if want[path] != have[path]
    ]
    return problems


def write(release: Release, target: Path) -> None:
    """Replace the vendored files in ``target`` with those of ``release``."""
    for relative in vendored_files(target):
        (target / relative).unlink()
    for path in sorted(target.rglob("*"), reverse=True):
        if path.is_dir() and path.name != "__pycache__" and not any(path.iterdir()):
            path.rmdir()
    for relative, data in expected_files(release).items():
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)


def main(argv: list[str] | None = None) -> int:
    """Run the command line; return the exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("archive", nargs="?", help=f"the release archive (default: ${ENVIRONMENT})")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sha256", help="write the vendored data, pinning this archive digest")
    mode.add_argument("--check", action="store_true", help="compare the vendored data only")
    parser.add_argument("--target", type=Path, default=TARGET, help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    target: Path = arguments.target
    try:
        archive = archive_path(arguments.archive)
        pin: str = pinned(target) if arguments.check else arguments.sha256.lower()
        if not _SHA256.fullmatch(pin):
            raise VendorError(f"not a SHA-256: {pin}")
        release = read_release(archive, pin)
        if arguments.check:
            problems = check(release, target)
            print(
                f"spec-data: {len(release.files)} files of specification {release.version} "
                f"checked against {archive.name}, {len(problems)} difference(s)"
            )
            for problem in problems:
                print(f"  {problem}")
            return 1 if problems else 0
        write(release, target)
        print(f"vendored {len(release.files)} files of specification {release.version}")
    except VendorError as problem:
        print(f"spec-data: {problem}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
