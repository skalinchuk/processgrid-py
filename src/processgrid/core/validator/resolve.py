"""The packages of a world, and the resolution of references, names and files among them.

**Packages.** A document named ``processgrid.yaml``, or ending in ``/processgrid.yaml``, that holds
a ``Package`` manifest is the descriptor of a package whose root is its directory; every other
document belongs to the package at the nearest root above it (``World``). A world without a
descriptor has no package: its manifests form one set in which every manifest sees every other,
and so do the manifests of a world with descriptors that lie under no root.

**Visibility.** A manifest of a package sees every manifest of its own package and the exported
manifests of the packages its package depends on directly ("Exports and resolution of
references"). The dependency graph holds one version of each package: the highest version among
the packages of the world that satisfies every range on that name in the descriptors of the world.

**Resolution** of a reference ``name@range`` or a name, from a manifest, among the manifests it
sees (``Resolver.resolve``) gives a value:

- ``Resolved``: the manifest it names. A reference resolves to the highest version that
  satisfies its range; a name without a range to every version of that kind and name, which a
  position that names one through a channel selects among later.
- ``Unavailable`` (``PGV015``), ``OtherKind`` (``PGV016``), ``Ambiguous`` (``PGV017``): why it does
  not resolve, as the rule that reports it needs.
- ``Suppressed``: it does not resolve, and is not reported, because a manifest it may name was
  rejected earlier (its schema, or the descriptor of the package that decides what it sees).

**Files.** ``resolve_file`` resolves the path of a file reference, or of a reference to a schema
file, from the directory of its manifest, inside the package and through its symbolic links:
``Found``, ``Outside`` the package, or ``Missing``.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from processgrid.core._json import JsonObject
from processgrid.core.validator.positions import Reference
from processgrid.core.validator.versions import Version, parse_range
from processgrid.core.validator.world import File, Link, is_descriptor_name, root_of

EXPORTED_KINDS = {
    "skills": "Skill",
    "agents": "Agent",
    "processes": "Process",
    "connections": "Connection",
    "evalSuites": "EvalSuite",
}
"""The members of ``exports`` and the kind each lists."""


@dataclass(frozen=True, slots=True, eq=False)
class Manifest:
    """A manifest valid under the schema of its kind: its document, identity and package root.

    ``version`` is the version of a versioned kind, ``None`` for another kind; ``root`` is the root
    of its package, ``None`` when it belongs to no package.
    """

    source: str
    value: JsonObject
    kind: str
    name: str
    version: Version | None
    root: str | None

    @property
    def directory(self) -> str:
        """The directory of the document, from which its file references are written."""
        return self.source.rsplit("/", 1)[0] if "/" in self.source else ""

    def describe(self) -> str:
        """Return the manifest as a message names it: kind, name, version and document."""
        version = f" {self.version}" if self.version is not None else ""
        return f"{self.kind} '{self.name}'{version} in {self.source}"


@dataclass(frozen=True, slots=True)
class Rejected:
    """A manifest that was read but that its schema rejects, with its kind and name if known."""

    source: str
    kind: str | None
    name: str | None
    root: str | None


@dataclass(frozen=True, slots=True, eq=False)
class Package:
    """A package of the world: its root, and what its descriptor says when the schema accepts it.

    ``complete`` is false when the descriptor was rejected: what its manifests see is not known.
    """

    root: str
    descriptor: Manifest | None
    dependencies: tuple[tuple[str, str], ...] = ()
    exports: frozenset[tuple[str, str]] = frozenset()

    @property
    def complete(self) -> bool:
        """Whether the descriptor was accepted, so that the package's visibility is known."""
        return self.descriptor is not None


def _package(root: str, descriptor: Manifest | None) -> Package:
    if descriptor is None:
        return Package(root, None)
    spec = descriptor.value.get("spec")
    spec = spec if isinstance(spec, dict) else {}
    dependencies = spec.get("dependencies")
    exports = spec.get("exports")
    exported: set[tuple[str, str]] = set()
    for member, names in (exports if isinstance(exports, dict) else {}).items():
        kind = EXPORTED_KINDS.get(member)
        if kind is not None and isinstance(names, list):
            exported.update((kind, str(name)) for name in names)
    return Package(
        root,
        descriptor,
        tuple(
            (str(name), str(text))
            for name, text in (dependencies if isinstance(dependencies, dict) else {}).items()
        ),
        frozenset(exported),
    )


@dataclass(frozen=True, slots=True)
class Resolved:
    """What a reference or name resolves to: one manifest, or every version for a name."""

    manifests: tuple[Manifest, ...]

    @property
    def manifest(self) -> Manifest:
        """The manifest resolved to: the highest version."""
        return self.manifests[-1]


@dataclass(frozen=True, slots=True)
class Unavailable:
    """No manifest of an allowed kind, name and range is visible (``PGV015``).

    ``versions`` are the versions of that name and an allowed kind that are visible but do not
    satisfy the range; ``candidates`` the names of the visible manifests of the allowed kinds.
    """

    versions: tuple[str, ...]
    candidates: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OtherKind:
    """Only manifests of other kinds have the name (``PGV016``): ``found`` are their kinds."""

    found: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Ambiguous:
    """The reference names several manifests (``PGV017``): of several kinds or packages."""

    candidates: tuple[Manifest, ...]


@dataclass(frozen=True, slots=True)
class Suppressed:
    """The reference does not resolve, and is not reported: a manifest it may name was rejected."""


type Resolution = Resolved | Unavailable | OtherKind | Ambiguous | Suppressed
"""The result of resolving a reference or a name."""


@dataclass(frozen=True, slots=True)
class _Seen:
    """A manifest visible to another, with the package it is visible from (``None``: none)."""

    manifest: Manifest
    origin: str | None


def _highest(manifests: Iterable[Manifest]) -> list[Manifest]:
    return sorted(manifests, key=lambda m: (m.version.key() if m.version else (), m.source))


@dataclass(eq=False)
class Resolver:
    """The packages of a world and the resolution of references among its accepted manifests."""

    manifests: Sequence[Manifest]
    rejected: Sequence[Rejected]
    roots: frozenset[str]
    packages: dict[str, Package] = field(init=False)
    selected: dict[str, Package] = field(init=False)

    def __post_init__(self) -> None:
        """Build the packages from their roots and select one version of each dependency."""
        descriptors = {
            m.root: m
            for m in self.manifests
            if m.kind == "Package" and is_descriptor_name(m.source) and m.root == root_of(m.source)
        }
        self.packages = {root: _package(root, descriptors.get(root)) for root in self.roots}
        ranges: dict[str, list[str]] = {}
        for package in self.packages.values():
            for name, text in package.dependencies:
                ranges.setdefault(name, []).append(text)
        self.selected = {}
        for name, texts in ranges.items():
            parsed = [parse_range(text) for text in texts]
            candidates = [
                p
                for p in self.packages.values()
                if p.descriptor is not None
                and p.descriptor.name == name
                and p.descriptor.version is not None
                and all(r is not None and r.admits(p.descriptor.version) for r in parsed)
            ]
            if candidates:
                best = _highest(p.descriptor for p in candidates if p.descriptor is not None)[-1]
                self.selected[name] = self.packages[str(best.root)]

    def package_of(self, manifest: Manifest | Rejected) -> Package | None:
        """Return the package of ``manifest``; ``None`` when it belongs to none."""
        return None if manifest.root is None else self.packages[manifest.root]

    def _sources(
        self, manifest: Manifest
    ) -> list[tuple[str | None, frozenset[tuple[str, str]] | None]]:
        """Return the packages ``manifest`` sees, each with the names it exports (``None``: all)."""
        own = self.package_of(manifest)
        if own is None:
            return [(None, None)]
        seen: list[tuple[str | None, frozenset[tuple[str, str]] | None]] = [(own.root, None)]
        for name, _ in own.dependencies:
            dependency = self.selected.get(name)
            if dependency is not None and dependency is not own:
                seen.append((dependency.root, dependency.exports))
        return seen

    def visible(self, manifest: Manifest) -> list[_Seen]:
        """Return the manifests that ``manifest`` sees, each with the package it is seen from."""
        found: list[_Seen] = []
        for root, exports in self._sources(manifest):
            found += [
                _Seen(other, root)
                for other in self.manifests
                if other.root == root and (exports is None or (other.kind, other.name) in exports)
            ]
        return found

    def _rejected_target(self, manifest: Manifest, reference: Reference) -> bool:
        """Whether a rejected manifest that ``manifest`` sees may be what ``reference`` names."""
        roots = {root for root, _ in self._sources(manifest)}
        return any(
            other.root in roots
            and other.name in (None, reference.name)
            and (other.kind is None or other.kind in reference.kinds)
            for other in self.rejected
        )

    def resolve(self, manifest: Manifest, reference: Reference) -> Resolution:
        """Return what ``reference``, written in ``manifest``, resolves to (see the module)."""
        named = [seen for seen in self.visible(manifest) if seen.manifest.name == reference.name]
        allowed = [seen for seen in named if seen.manifest.kind in reference.kinds]
        for kind in reference.kinds:
            group = [seen for seen in allowed if seen.manifest.kind == kind]
            if len({seen.origin for seen in group}) > 1:
                return Ambiguous(tuple(_highest(seen.manifest for seen in group)))
        admitted = [seen.manifest for seen in allowed]
        if reference.ranged:
            interval = parse_range(reference.range) if reference.range else None
            admitted = [
                m
                for m in admitted
                if interval is not None and m.version is not None and interval.admits(m.version)
            ]
        kinds = sorted({m.kind for m in admitted}, key=reference.kinds.index)
        if len(kinds) > 1:
            return Ambiguous(tuple(_highest(m for m in admitted if m.kind == k)[-1] for k in kinds))
        if kinds:
            ordered = tuple(_highest(admitted))
            return Resolved(ordered[-1:] if reference.ranged else ordered)
        own = self.package_of(manifest)
        if (own is not None and not own.complete) or self._rejected_target(manifest, reference):
            return Suppressed()
        others = sorted({seen.manifest.kind for seen in named} - set(reference.kinds))
        if not allowed and others:
            return OtherKind(tuple(others))
        candidates = sorted(
            {
                seen.manifest.name
                for seen in self.visible(manifest)
                if seen.manifest.kind in reference.kinds
            }
        )
        versions = [
            str(seen.manifest.version) for seen in allowed if seen.manifest.version is not None
        ]
        return Unavailable(tuple(sorted(set(versions))), tuple(candidates))


@dataclass(frozen=True, slots=True)
class Found:
    """The file a path resolves to: its name in the world, and its bytes.

    ``content`` is ``None`` for a document of manifests whose data was given already read.
    """

    path: str
    content: bytes | None


@dataclass(frozen=True, slots=True)
class Outside:
    """The path leads outside the package (``PGV018``)."""


@dataclass(frozen=True, slots=True)
class Missing:
    """No regular file is at the path (``PGV019``); ``reason`` says why, when there is more."""

    path: str
    reason: str = ""


type FileResolution = Found | Outside | Missing
"""The result of resolving the path of a file."""


LINKS = 40
"""The most symbolic links a path passes through, as on Linux; more form a cycle."""


def _walk(start: list[str], path: str, floor: int) -> list[str] | None:
    """Return the segments of ``path`` from ``start``; ``None`` if it climbs below ``floor``."""
    segments = list(start)
    for segment in path.split("/"):
        if segment == "..":
            if len(segments) <= floor:
                return None
            segments.pop()
        elif segment not in ("", "."):
            segments.append(segment)
    return segments


def resolve_file(  # noqa: PLR0911 - one return for each outcome of the resolution
    files: Mapping[str, File],
    documents: frozenset[str],
    directory: str,
    root: str | None,
    path: str,
) -> FileResolution:
    """Resolve ``path``, written in a document of ``directory``, inside the package at ``root``.

    ``files`` are the files of the world and ``documents`` the names of its documents of manifests,
    each a file of its package too. A manifest of no package is inside the top.
    """
    floor = len(root.split("/")) if root else 0
    segments = _walk(directory.split("/") if directory else [], path, floor)
    for _ in range(LINKS + 1):
        if segments is None:
            return Outside()
        for index, _segment in enumerate(segments, start=1):
            prefix = segments[:index]
            entry = files.get("/".join(prefix))
            if isinstance(entry, Link):
                if entry.target.startswith("/"):
                    return Outside()
                # The target is written from the directory that holds the link.
                start = _walk(prefix[:-1], entry.target, floor)
                segments = None if start is None else start + segments[index:]
                break
        else:
            name = "/".join(segments)
            content = files.get(name)
            if isinstance(content, bytes):
                return Found(name, content)
            if name in documents:
                return Found(name, None)
            if any(other.startswith(name + "/") for other in (*files, *documents)):
                return Missing(name, " (it is a directory)")
            return Missing(name)
    return Missing(path, " (its symbolic links form a cycle)")
