"""The lockfiles of the packages of a world, read once for all who ask.

A lockfile decides two things: which versions the graph of its package selects ("Selection":
"Once it exists, the versions it records are used as long as they still satisfy the ranges"), which
the resolver asks (``ReadLockfile.versions``), and what the rules ``PGV073`` to ``PGV075`` compare.
It is among the files of the packages, **P**, so a world without files has none.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.digests import LOCKFILE
from processgrid.core.documents import Parsed, read_yaml
from processgrid.core.schema.validation import SchemaSet
from processgrid.core.validator.versions import Version
from processgrid.core.validator.world import File

SCHEMA = "schemas/lockfile.schema.json"
"""The schema of the lockfile."""


@dataclass(frozen=True, slots=True)
class ReadLockfile:
    """A lockfile as reading and its schema leave it.

    ``reading`` holds the diagnostics of reading and ``schema`` those of the schema; ``value`` is
    the data when there are none of either, and ``references`` the entries of ``references`` as
    they are written, also when the schema rejects one.
    """

    reading: tuple[Diagnostic, ...]
    schema: tuple[Diagnostic, ...] = ()
    value: JsonObject | None = None
    references: tuple[JsonValue, ...] = ()

    def versions(self) -> dict[str, Version]:
        """Return the version recorded for each package; none of a lockfile that is not valid."""
        packages = None if self.value is None else self.value["packages"]
        found: dict[str, Version] = {}
        for name, entry in (packages if isinstance(packages, dict) else {}).items():
            # The schema accepts the lockfile, so each entry is an object with a version.
            text = entry["version"] if isinstance(entry, dict) else ""  # pragma: no mutate
            version = Version.parse(str(text))
            if version is not None:
                found[name] = version
        return found


def lockfile_of(root: str) -> str:
    """Return the name of the lockfile of the package at ``root``."""
    return f"{root}/{LOCKFILE}" if root else LOCKFILE


def read_lockfile(content: bytes, schemas: SchemaSet) -> ReadLockfile:
    """Read a lockfile and check it against its schema; the diagnostics name no source."""
    reading = read_yaml(content)
    if not isinstance(reading, Parsed):
        return ReadLockfile(reading.diagnostics)
    # An entry recorded twice is the subject of PGV074, which reports it at the second: that the
    # entries are not unique, which the schema finds too, is not said again.
    unique = schemas.table.code_for("uniqueItems")
    problems = tuple(d for d in schemas.validate(reading.value, SCHEMA) if d.code != unique)
    data = reading.value if isinstance(reading.value, dict) else {}
    references = data.get("references")
    return ReadLockfile(
        (),
        problems,
        None if problems else data,
        tuple(references) if isinstance(references, list) else (),
    )


def read_lockfiles(
    files: Mapping[str, File] | None, roots: Iterable[str], schemas: SchemaSet
) -> dict[str, ReadLockfile]:
    """Return the lockfile of each package of ``roots`` that has one, by root.

    A symbolic link is no lockfile.
    """
    found: dict[str, ReadLockfile] = {}
    for root in roots:
        content = (files or {}).get(lockfile_of(root))
        if isinstance(content, bytes):
            found[root] = read_lockfile(content, schemas)
    return found
