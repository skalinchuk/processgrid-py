"""The packages of a world, and the resolution of references, names and files among them.

**Packages.** A document named ``processgrid.yaml``, or ending in ``/processgrid.yaml``, that holds
a ``Package`` manifest is the descriptor of a package whose root is its directory; every other
document belongs to the package at the nearest root above it (``World``). A world without a
descriptor has no package: its manifests form one set in which every manifest sees every other,
and so do the manifests of a world with descriptors that lie under no root.

**Visibility.** A manifest of a package sees every manifest of its own package and the exported
manifests of the packages its package depends on directly ("Exports and resolution of
references"). The dependency graph of a package holds one version of each package of it
(``Graph``): among the packages of the world, the version that the lockfile of the package records
while it satisfies every range on that name in the descriptors of the versions selected for the
graph, and otherwise the highest that does. A dependency that no version satisfies is not seen;
when a descriptor that was not accepted may describe it, it is not known.

**Resolution** of a reference ``name@range`` or a name, from a manifest, among the manifests it
sees (``Resolver.resolve``) gives a value:

- ``Resolved``: the manifest it names. A reference resolves to the highest version that
  satisfies its range; a name without a range to every version of that kind and name, which a
  position that names one through a channel selects among later.
- ``Unavailable`` (``PGV015``), ``OtherKind`` (``PGV016``), ``Ambiguous`` (``PGV017``): why it does
  not resolve, as the rule that reports it needs.
- ``Suppressed``: it does not resolve, and is not reported, because a manifest it may name was
  rejected earlier: by its schema, unless it writes a version outside the range, or because the
  descriptor of the package that decides what it sees, or of a dependency it may lie in, was not
  accepted. So is a reference that would resolve to a lower version than a rejected manifest it
  may name writes.

**Files.** ``resolve_file`` resolves the path of a file reference, or of a reference to a schema
file, from the directory of its manifest, inside the package and through its symbolic links:
``Found``, ``Outside`` the package, or ``Missing``.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, field

from processgrid.core._json import JsonObject
from processgrid.core.validator.positions import Reference
from processgrid.core.validator.versions import Range, Version, parse_range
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
    """A manifest that was read but that its schema rejects, with its kind and name if known.

    ``version`` is the version its metadata writes, when that is a version.
    """

    source: str
    kind: str | None
    name: str | None
    root: str | None
    version: Version | None = None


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


def _precedence(version: Version | None) -> tuple[object, ...]:
    """Return the key that orders ``version``; no version is below every version."""
    return version.key() if version is not None else ()


def _highest(manifests: Iterable[Manifest]) -> list[Manifest]:
    return sorted(manifests, key=lambda m: (_precedence(m.version), m.source))


def _ranges(packages: Iterable[Package], own: str) -> dict[str, tuple[str, ...]]:
    """Return the ranges the descriptors of ``packages`` write on each package but ``own``."""
    ranges: dict[str, list[str]] = {}
    for package in packages:
        for name, text in package.dependencies:
            if name != own:
                ranges.setdefault(name, []).append(text)
    return {name: tuple(sorted(set(texts))) for name, texts in sorted(ranges.items())}


def _admitting(texts: Sequence[str]) -> Callable[[Version], bool]:
    """Return whether a version satisfies every range of ``texts``, as a function of the version."""
    parsed = [parse_range(text) for text in texts]
    return lambda version: all(r is not None and r.admits(version) for r in parsed)


@dataclass(frozen=True, slots=True, eq=False)
class Graph:
    """The dependency graph of a package, with one version selected for each package of it.

    ``selected`` holds the version of each package of the graph by its name, the root's included.
    ``unresolved`` holds, for each package that no version satisfies, the ranges on it written in
    the descriptors of the selected versions; ``unknown`` the packages that no accepted version
    satisfies but that a descriptor that was not accepted may describe: whether they resolve is
    not known. ``hidden`` holds the packages that may hold, unseen, what a reference names: the
    unknown ones, and in a graph that is not a top's the unresolved ones too, which nothing reports.
    """

    selected: Mapping[str, Package]
    unresolved: Mapping[str, tuple[str, ...]]
    unknown: frozenset[str]
    hidden: frozenset[str]

    def below(self, package: Package) -> dict[str, tuple[str | None, bool]]:
        """Return what the graph selects for each package that ``package`` leads to, by name.

        That is the root of the version selected, ``None`` without one, and whether it is hidden:
        all that the graph decides of what the manifests of ``package``, and those they lead to,
        see.
        """
        found: dict[str, tuple[str | None, bool]] = {}
        pending = [package]
        for each in pending:
            for name, _ in each.dependencies:
                if name not in found:
                    selected = self.selected.get(name)
                    # What it returns is only compared: turned over, both sides stay as alike.
                    hidden = name in self.hidden  # pragma: no mutate
                    found[name] = (selected.root if selected else None, hidden)
                    pending += [selected] if selected else []
        return found


def _agree(graphs: Mapping[str, Graph], graph: Graph) -> bool:
    """Whether the packages of ``graph`` see in it what they see in ``graphs``, those it holds."""
    return all(
        package.root not in graphs or graphs[package.root].below(package) == graph.below(package)
        for package in graph.selected.values()
    )


@dataclass(frozen=True, slots=True, eq=False)
class View:
    """One way to see the manifests of a world: the graph that each package is seen in.

    ``graphs`` holds the graph by the root of the package; a package it does not hold is seen in
    its own graph. ``checked`` are the roots of the packages that are checked in this view.
    """

    graphs: dict[str, Graph]
    checked: set[str] = field(default_factory=set[str])


@dataclass(eq=False)
class Resolver:
    """The packages of a world and the resolution of references among its accepted manifests.

    ``recorded`` gives the versions that the lockfile of a package records, by root and name.
    Every package with an accepted descriptor has its own dependency graph (``graphs``, by root).
    A package that no package of another name depends on is a **top**. A package is checked in the
    graph of every top that selects it, because what its manifests see may differ from one to the
    next. A package that no top selects, such as a version of a dependency that is not the one
    selected, is checked in its own graph, but that graph is not reported on: where it cannot be
    resolved, what its manifests see is not known.

    The resolver resolves in one **view** (``View``), which sees each package in one graph
    (``home``); ``views`` are as many as it takes to check every package in each of its graphs.
    Graphs that share no package, or that select the same below those they share, are in one view,
    so most worlds have one, and it is the one of a new resolver. ``within`` and ``through`` give
    the resolver of a graph and of another view.
    """

    manifests: Sequence[Manifest]
    rejected: Sequence[Rejected]
    roots: frozenset[str]
    recorded: Mapping[str, Mapping[str, Version]] = field(
        default_factory=dict[str, Mapping[str, Version]]
    )
    packages: dict[str, Package] = field(init=False)
    graphs: dict[str, Graph] = field(init=False)
    tops: frozenset[str] = field(init=False)
    views: tuple[View, ...] = field(init=False)
    home: Mapping[str, Graph] = field(init=False)
    _versions: dict[str, tuple[Manifest, Version]] = field(init=False)
    _unaccepted: list[Rejected | None] = field(init=False)

    def __post_init__(self) -> None:
        """Build the packages from their roots and select the versions of each graph."""
        descriptors = {
            m.root: m
            for m in self.manifests
            if m.kind == "Package" and is_descriptor_name(m.source) and m.root == root_of(m.source)
        }
        self.packages = {root: _package(root, descriptors.get(root)) for root in self.roots}
        self._versions = {
            root: (package.descriptor, package.descriptor.version)
            for root, package in sorted(self.packages.items())
            if package.descriptor is not None and package.descriptor.version is not None
        }
        described = {root: descriptor for root, (descriptor, _) in self._versions.items()}
        # The descriptors that were not accepted; ``None`` for one that could not be read.
        self._unaccepted = [
            next(
                (
                    other
                    for other in self.rejected
                    if is_descriptor_name(other.source) and root_of(other.source) == root
                ),
                None,
            )
            for root, package in self.packages.items()
            if not package.complete
        ]
        depended = {
            name
            for root, descriptor in described.items()
            for name, _ in self.packages[root].dependencies
            if name != descriptor.name
        }
        self.tops = frozenset(
            root for root, descriptor in described.items() if descriptor.name not in depended
        )
        self.graphs = {root: self._select(self.packages[root]) for root in described}
        self.views = self._views()
        self.home = {**self.graphs, **self.views[0].graphs}

    def _views(self) -> tuple[View, ...]:
        """Return the views that check every package in each graph it is to be checked in."""
        checks = [
            (self.graphs[top], [p.root for p in self.graphs[top].selected.values()])
            for top in sorted(self.tops)
        ]
        reached = {root for _, roots in checks for root in roots}
        checks += [(graph, [root]) for root, graph in self.graphs.items() if root not in reached]
        views: list[View] = []
        for graph, roots in checks:
            view = next((view for view in views if _agree(view.graphs, graph)), None)
            if view is None:
                view = View({})
                views.append(view)
            view.graphs.update((package.root, graph) for package in graph.selected.values())
            view.checked.update(roots)
        return tuple(views) or (View({}),)

    def through(self, view: View) -> "Resolver":
        """Return the resolver of the same world that resolves in ``view``."""
        other = copy(self)
        other.home = {**self.graphs, **view.graphs}
        return other

    def within(self, graph: Graph) -> "Resolver":
        """Return the resolver of the same world that sees the packages of ``graph`` in it."""
        return self.through(View({p.root: graph for p in graph.selected.values()}))

    def _undescribed(self, name: str, fits: Callable[[Version], bool]) -> bool:
        """Whether a descriptor that was not accepted may be a version of ``name`` that ``fits``.

        One that could not be read, or that writes no name or no version, may be any.
        """
        return any(
            other is None
            or (other.name in (None, name) and (other.version is None or fits(other.version)))
            for other in self._unaccepted
        )

    def _best(self, name: str, texts: Sequence[str], recorded: Version | None) -> Package | None:
        """Return the version of the package ``name`` to select among those every range admits.

        That is the version the lockfile recorded, while every range admits it, and otherwise the
        highest. A recorded version that no package supplies is passed over, unless a descriptor
        that was not accepted may be the one that does: then which is selected is not known.
        """
        admitted = _admitting(texts)
        candidates = [
            (descriptor, version)
            for descriptor, version in self._versions.values()
            if descriptor.name == name and admitted(version)
        ]
        if recorded is not None and admitted(recorded):
            kept = [found for found in candidates if found[1].key() == recorded.key()]
            if kept or self._undescribed(name, lambda version: version.key() == recorded.key()):
                candidates = kept
        if not candidates:
            return None
        return self.packages[str(_highest(descriptor for descriptor, _ in candidates)[-1].root)]

    def _select(self, root: Package) -> Graph:
        """Select one version of each package of the graph of ``root``.

        The selection is the version of each package that the lockfile of ``root`` records, or else
        the highest, that satisfies the ranges on it in the descriptors of the versions selected
        for the others (``_best``). It is found by selecting again
        from the ranges of the last selection until nothing changes: as many rounds as there are
        packages reach that point on a graph without a cycle, and bound it on one with a cycle.
        """
        own = self._versions[root.root][0].name
        recorded = self.recorded.get(root.root, {})
        selected: dict[str, Package] = {own: root}
        for _ in range(len(self.packages)):
            chosen = {own: root}
            for name, texts in _ranges(selected.values(), own).items():
                best = self._best(name, texts, recorded.get(name))
                if best is not None:
                    chosen[name] = best
            if chosen == selected:
                break
            selected = chosen
        # The root is always selected, so whether its own name is left out changes nothing here.
        ranges = _ranges(selected.values(), own)  # pragma: no mutate
        missing = {name: texts for name, texts in ranges.items() if name not in selected}
        unknown = frozenset(
            name for name, texts in missing.items() if self._undescribed(name, _admitting(texts))
        )
        unresolved = {name: texts for name, texts in missing.items() if name not in unknown}
        # What a top's graph cannot resolve is reported, and what another's cannot is not known.
        hidden = unknown if root.root in self.tops else frozenset(missing)
        return Graph(selected, unresolved, unknown, hidden)

    def dependency(self, package: Package, name: str) -> Package | None:
        """Return the version of ``name`` that the graph ``package`` is seen in selects."""
        graph = self.home.get(package.root)
        return None if graph is None else graph.selected.get(name)

    def _hidden(self, own: Package) -> bool:
        """Whether a dependency of ``own`` may hold what its manifests refer to, unseen."""
        graph = self.home.get(own.root)
        return graph is not None and any(name in graph.hidden for name, _ in own.dependencies)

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
            dependency = self.dependency(own, name)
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

    def _rejected_targets(self, manifest: Manifest, reference: Reference) -> list[Rejected]:
        """Return the rejected manifests ``manifest`` sees that may be what ``reference`` names.

        A manifest of a dependency is seen only when the dependency exports its kind and name.
        """
        return [
            other
            for root, exports in self._sources(manifest)
            for other in self.rejected
            if any(
                other.root == root
                and other.name in (None, reference.name)
                and other.kind in (None, kind)
                and (exports is None or (kind, reference.name) in exports)
                for kind in reference.kinds
            )
        ]

    def _rejected_above(
        self, manifest: Manifest, reference: Reference, interval: Range, best: Manifest
    ) -> bool:
        """Whether ``reference`` may name a rejected manifest of a version above ``best``.

        That is a rejected manifest it may name whose written version satisfies ``interval``, the
        range of the reference, and is higher than the one it resolves to among the accepted ones.
        """
        return any(
            other.version is not None
            and interval.admits(other.version)
            and _precedence(other.version) > _precedence(best.version)
            for other in self._rejected_targets(manifest, reference)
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
        interval = None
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
            above = interval is not None and self._rejected_above(
                manifest, reference, interval, ordered[-1]
            )
            return (
                Suppressed() if above else Resolved(ordered[-1:] if reference.ranged else ordered)
            )
        own = self.package_of(manifest)
        unknown = own is not None and (not own.complete or self._hidden(own))
        # A rejected manifest of a version that the range does not admit could never be named.
        if unknown or any(
            interval is None or other.version is None or interval.admits(other.version)
            for other in self._rejected_targets(manifest, reference)
        ):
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
