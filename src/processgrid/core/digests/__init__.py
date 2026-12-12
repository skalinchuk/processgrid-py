"""Digests of manifests, files and packages, as the specification defines them.

A digest is ``sha256:`` and the SHA-256 hash, in lower-case hexadecimal, of some bytes. The digest
of a file is that of its exact bytes. The digest of a JSON value is that of its canonical JSON. The
digest of a manifest is that of its digest document, ``{"files": {...}, "manifest": <data>}``,
where ``files`` maps the path of every file the manifest refers to (relative to the directory that
holds the manifest) to that file's digest. The digest of a package is the digest of its descriptor
with every file of the package in ``files``, keyed by its path from the root of the package.

The core reads no files: the bytes of every file are passed in.
"""

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import replace

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import Canonical, NotCanonical, canonical

PREFIX = "sha256:"
"""The prefix of every digest: the name of the hash function."""

DESCRIPTOR = "processgrid.yaml"
"""The descriptor of a package, at its root: the manifest whose digest is the package's."""

LOCKFILE = "processgrid.lock"
"""The lockfile of a package, at its root: not one of the files of the package."""


_MANIFEST = "/manifest"
"""The pointer of the manifest in its digest document."""


def _hash(data: bytes) -> str:
    return PREFIX + hashlib.sha256(data).hexdigest()


def file_digest(data: bytes) -> str:
    """Return the digest of a file from its exact bytes, which are not normalised in any way."""
    return _hash(data)


def value_digest(value: JsonValue, *, source: str | None = None) -> str | NotCanonical:
    """Return the digest of a JSON value: the hash of its canonical JSON.

    A value with a number that does not survive canonical JSON has no digest; its diagnostics,
    which name ``source``, are returned instead.
    """
    form = canonical(value, source=source)
    return _hash(form.data) if isinstance(form, Canonical) else form


def digest_document(manifest: JsonValue, files: Mapping[str, bytes]) -> JsonObject:
    """Return the digest document of ``manifest`` and the files it refers to, by path."""
    return {
        "manifest": manifest,
        "files": {path: file_digest(data) for path, data in files.items()},
    }


def manifest_digest(
    manifest: JsonValue, files: Mapping[str, bytes] | None = None, *, source: str | None = None
) -> str | NotCanonical:
    """Return the digest of ``manifest``, the data it was read into, and of the files it refers to.

    ``files`` maps the path of each file the manifest refers to, by a file reference or by a
    reference to a schema file, directly or through another schema file, to its bytes. A manifest
    whose data has a number that does not survive canonical JSON has no digest; its diagnostics
    point into ``manifest``, the document that ``source`` names, not into the digest document.
    """
    digest = value_digest(digest_document(manifest, files or {}), source=source)
    if isinstance(digest, str):
        return digest
    # Every number of the digest document is in its manifest: the files have digests, strings.
    return NotCanonical(
        tuple(
            replace(diagnostic, pointer=diagnostic.pointer.removeprefix(_MANIFEST))
            for diagnostic in digest.diagnostics
        )
    )


def _check_path(path: str) -> None:
    # An empty path, a leading or trailing "/" and "//" each make an empty segment.
    if "\\" in path or "" in path.split("/"):
        raise ValueError(f"not a relative path with '/' between non-empty segments: {path!r}")


def package_files(paths: Iterable[str]) -> list[str]:
    """Return the files of a package among the paths of the regular files under its root.

    Left out are the descriptor and the lockfile at the root, and every file with a segment of its
    path that begins with ``.``. The paths are relative to the root, with ``/`` as separator;
    another form is a defect of the caller and raises ``ValueError``.
    """
    kept: list[str] = []
    for path in paths:
        _check_path(path)
        if path in (DESCRIPTOR, LOCKFILE):
            continue
        if any(segment.startswith(".") for segment in path.split("/")):
            continue
        kept.append(path)
    return sorted(kept)


def package_digest(
    descriptor: JsonValue, files: Mapping[str, bytes], *, source: str | None = None
) -> str | NotCanonical:
    """Return the digest of a package from the data of its descriptor and its files.

    ``files`` maps the path of every regular file under the root of the package to its bytes; the
    files that are not files of the package (``package_files``) are left out here. Diagnostics
    point into ``descriptor``, the document that ``source`` names.
    """
    kept = package_files(files)
    return manifest_digest(descriptor, {path: files[path] for path in kept}, source=source)


__all__ = [
    "DESCRIPTOR",
    "LOCKFILE",
    "PREFIX",
    "digest_document",
    "file_digest",
    "manifest_digest",
    "package_digest",
    "package_files",
    "value_digest",
]
