"""The data of the pinned ProcessGrid specification that the engine reads at run time.

The files here are vendored from the specification's release archive by
``scripts/vendor_spec.py`` and are never edited by hand; ``MANIFEST.json`` records the version,
the digest of the archive and the SHA-256 of every file. The core never imports this package and
reads no files: what it needs is loaded here and handed to it as a value.

``candidate`` makes every function here read the data of another release, given as bytes, for the
time of a ``with`` block: the conformance suite of a later release than the pinned one can then be
run against the data it was written for, without touching the vendored files.
"""

import hashlib
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from importlib import resources

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, read_json
from processgrid.core.schema.validation import SchemaSet

MANIFEST = "MANIFEST.json"


@dataclass(frozen=True, eq=False)
class Release:
    """The data of a release other than the vendored one: its version and its files by path.

    Two releases are the same only when they are one object, so that what is loaded from one is
    never taken for what another holds.
    """

    version: str
    data: Mapping[str, bytes]


_CANDIDATE: ContextVar[Release | None] = ContextVar("candidate", default=None)


@contextmanager
def candidate(release: Release) -> Generator[Release]:
    """Read the data of ``release`` in place of the vendored data until the block ends."""
    token = _CANDIDATE.set(release)
    try:
        yield release
    finally:
        _CANDIDATE.reset(token)


def current() -> Release | None:
    """Return the release read in place of the vendored data; ``None`` for the vendored data."""
    return _CANDIDATE.get()


def read_bytes(path: str) -> bytes:
    """Return the bytes of the vendored file ``path``, relative to the root of the specification.

    Under ``candidate``, the bytes of that release's file; ``FileNotFoundError`` when it has none.
    """
    release = current()
    if release is None:
        return resources.files(__package__).joinpath(path).read_bytes()
    if path not in release.data:
        raise FileNotFoundError(f"the release {release.version} has no file {path}")
    return release.data[path]


def read(path: str) -> JsonValue:
    """Return the JSON data of the vendored file ``path``, with exact numbers."""
    reading = read_json(read_bytes(path), source=path)
    if not isinstance(reading, Parsed):
        raise ValueError(f"the vendored file {path} is not JSON: {reading.diagnostics}")
    return reading.value


def manifest() -> JsonObject:
    """Return the manifest of the vendored data; under ``candidate``, of the release's files."""
    release = current()
    if release is not None:
        digests: JsonObject = {
            path: hashlib.sha256(data).hexdigest() for path, data in sorted(release.data.items())
        }
        return {"specVersion": release.version, "files": digests}
    value = read(MANIFEST)
    if not isinstance(value, dict):
        raise TypeError(f"{MANIFEST} is not an object")
    return value


def spec_version() -> str:
    """Return the version of the specification the data was vendored from."""
    version = manifest()["specVersion"]
    if not isinstance(version, str):
        raise TypeError(f"{MANIFEST} records no version")
    return version


def files() -> dict[str, str]:
    """Return the SHA-256 of every vendored file, by its path from the root of the specification."""
    recorded = manifest()["files"]
    if not isinstance(recorded, dict):
        raise TypeError(f"{MANIFEST} records no files")
    return {path: str(digest) for path, digest in recorded.items()}


def altered() -> list[str]:
    """Return the vendored files whose bytes no longer have the SHA-256 the manifest records."""
    return [
        path
        for path, digest in files().items()
        if hashlib.sha256(read_bytes(path)).hexdigest() != digest
    ]


def schemas() -> dict[str, JsonValue]:
    """Return every schema named in ``schemas/index.json``, by its name there."""
    index = read("schemas/index.json")
    if not isinstance(index, dict):
        raise TypeError("schemas/index.json is not an object")
    return {name: read(str(path)) for name, path in index.items()}


def schema_set() -> SchemaSet:
    """Return the vendored schemas of the specification as a ``SchemaSet``, loaded once.

    Every vendored file is handed to it, so that a reference among the schemas of the
    specification, the profile's meta-schema included, resolves without a fetch. Under
    ``candidate``, the schemas of that release, loaded once for it.
    """
    return _schema_set(current())


@cache
def _schema_set(release: Release | None) -> SchemaSet:
    del release  # the key of the cache: ``read`` reads the release that is current
    return SchemaSet({path: read(path) for path in files()})
