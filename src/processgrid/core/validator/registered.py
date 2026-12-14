"""The versions of a registry, **R**, once the manifests of a validation are applied to it.

The registry of a world holds the versions applied before, each with its manifest and its state
("Immutability", "Lifecycle"). The manifests of a versioned kind that are validated are applied to
it: one whose kind, name and version are those of a registered version is that version, and any
other enters it as a ``draft``. Two versions that differ only in build metadata have the same
precedence and are the same version for every rule of the lifecycle; they are found by their
``Version.key``.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.validator.context import Context
from processgrid.core.validator.positions import VERSIONED_KINDS
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.versions import Version

DRAFT = "draft"
"""The state a version enters the registry in."""


@dataclass(frozen=True, slots=True)
class Registered:
    """A version in the registry: its kind, name, version, state and manifest data.

    ``manifest`` is the manifest being applied when the version is one of them, else ``None``.
    """

    kind: str
    name: str
    version: Version
    state: str
    value: JsonValue
    manifest: Manifest | None = None


def _text(value: JsonValue, *members: str) -> str | None:
    for member in members:
        value = value.get(member) if isinstance(value, dict) else None
    return value if isinstance(value, str) else None


def before(context: Context) -> Iterator[Registered]:
    """Yield the versions registered before the manifests are applied; nothing without **R**."""
    registry = context.registry
    for entry in registry.versions if registry is not None else ():
        kind = _text(entry.manifest, "kind")
        name = _text(entry.manifest, "metadata", "name")
        text = _text(entry.manifest, "metadata", "version")
        version = None if text is None else Version.parse(text)
        if kind in VERSIONED_KINDS and name is not None and version is not None:
            yield Registered(str(kind), name, version, entry.state, entry.manifest)


def applied(context: Context) -> tuple[Registered, ...]:
    """Apply the manifests to the registry, without keeping the result; see ``after``."""
    found = list(before(context))
    for manifest in context.manifests:
        version = manifest.version
        if version is None:
            continue
        same = [
            index
            for index, other in enumerate(found)
            if (other.kind, other.name, str(other.version))
            == (manifest.kind, manifest.name, str(version))
        ]
        if same:
            entry = found[same[0]]
            found[same[0]] = Registered(
                entry.kind, entry.name, entry.version, entry.state, entry.value, manifest
            )
        else:
            found.append(
                Registered(manifest.kind, manifest.name, version, DRAFT, manifest.value, manifest)
            )
    return tuple(found)


def after(context: Context) -> tuple[Registered, ...]:
    """Return the versions of the registry once the manifests are applied to it."""
    return context.memo((applied,), lambda: applied(context))


def find(context: Context, kind: str, name: str, version: Version) -> Registered | None:
    """Return the version of ``kind`` and ``name`` with the precedence of ``version``, if any.

    A version being applied is preferred to one registered before with the same precedence.
    """
    found = [
        entry
        for entry in after(context)
        if (entry.kind, entry.name, entry.version.key()) == (kind, name, version.key())
    ]
    found.sort(key=lambda entry: entry.manifest is None)
    return found[0] if found else None
