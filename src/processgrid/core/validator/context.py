"""The context every rule receives: what the earlier rules accepted, and what they found out.

A rule is checked only on what the rules it depends on have accepted ("How the rules are
applied"). The context offers exactly that, so that no rule checks a precondition by hand:

- ``manifests``: the manifests that read and are valid under the schema of their kind, in the order
  of their names. A document that cannot be read, or a manifest that its schema rejects, is not
  among them; ``unreadable`` keeps the reading diagnostics of the former, for the rules of reading.
- ``files``, ``environment``, ``registry``, ``now``, ``engine``: the contexts of the world. A rule
  that declares a context among its needs is run only when the world gives it, and may rely on it.
- ``lockfiles``: the lockfile of each package that has one, by the root of the package.
- ``references``, ``resolve`` and ``target``: every reference and name of a manifest, and what it
  resolves to (``processgrid.core.validator.resolve``). A rule that needs what a reference names
  asks ``target`` and checks nothing for a reference that does not resolve.
- ``file_references`` and ``resolve_file``: the file references of a manifest, and the file a path
  written in it resolves to.
- ``type_positions``, ``type_problems`` and ``type_accepted``: the type positions of a manifest, the
  violations of the type profile there, computed once for every rule that asks, and whether the
  type at a position may be used.
- ``views`` and ``checks``: a package that several packages depend on may see other versions in
  the graph of each. A context sees every package in one graph, ``views`` gives one context for
  each way to see them, and ``checks`` says whether a finding is of the context that made it.
- ``memo``: a cache for what a later rule computes once and other rules share (the scope of a
  step, the effects of a skill, a digest), by a key of its own.
"""

from collections.abc import Callable, Hashable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, field
from fractions import Fraction
from typing import cast

from processgrid.core.diagnostics import Diagnostic
from processgrid.core.schema.validation import SchemaSet, check_types
from processgrid.core.validator.lockfiles import read_lockfiles
from processgrid.core.validator.positions import (
    FileReference,
    Reference,
    file_references,
    references,
)
from processgrid.core.validator.resolve import (
    FileResolution,
    Manifest,
    Package,
    Rejected,
    Resolution,
    Resolved,
    Resolver,
    resolve_file,
)
from processgrid.core.validator.world import Engine, Environment, File, Registry, World


@dataclass(frozen=True, slots=True)
class Accepted:
    """What reading and schema validation leave: the accepted manifests, and the others.

    ``rejected`` are the manifests that read but that their schemas reject, ``unreadable`` the
    reading diagnostics of the documents that cannot be read, and ``roots`` the roots of the
    packages, from the names of their descriptors.
    """

    manifests: Sequence[Manifest]
    rejected: Sequence[Rejected] = ()
    unreadable: Mapping[str, tuple[Diagnostic, ...]] = field(
        default_factory=dict[str, tuple[Diagnostic, ...]]
    )
    roots: frozenset[str] = frozenset()


class Context:
    """The shared state of one validation (see the module)."""

    def __init__(self, world: World, schemas: SchemaSet, accepted: Accepted) -> None:
        """Hold what ``accepted`` says of the documents of ``world``; ``schemas`` are the spec's."""
        self.world = world
        self.schemas = schemas
        self.manifests: tuple[Manifest, ...] = tuple(
            sorted(accepted.manifests, key=lambda m: m.source)
        )
        self.unreadable: Mapping[str, tuple[Diagnostic, ...]] = accepted.unreadable
        self.lockfiles = read_lockfiles(world.files, accepted.roots, schemas)
        self.resolver = Resolver(
            self.manifests,
            tuple(accepted.rejected),
            accepted.roots,
            {root: lockfile.versions() for root, lockfile in self.lockfiles.items()},
        )
        self.checked = self.resolver.views[0].checked
        graphs = self.resolver.graphs
        self._owners = {m.source: m.root for m in self.manifests if m.root in graphs}
        self._memo: dict[Hashable, object] = {}

    def views(self) -> "tuple[Context, ...]":
        """Return a context for each view of the packages (``Resolver``), this one the first.

        Each has a memo of its own: what a manifest sees, and all that follows from it, is of one
        view.
        """
        others: list[Context] = []
        for view in self.resolver.views[1:]:
            other = copy(self)
            other.resolver = self.resolver.through(view)
            other.checked = view.checked
            other._memo = {}
            others.append(other)
        return (self, *others)

    def checks(self, source: str) -> bool:
        """Whether what a rule finds in the document ``source`` is of this view.

        It is not for a manifest of a package that is checked in other views only. What is found in
        any other document is the same in every view: in a manifest of no package, or of one whose
        graph is not known, and in a lockfile, which is compared with the graph of its own package.
        """
        root = self._owners.get(source)
        return root is None or root in self.checked

    @property
    def files(self) -> Mapping[str, File] | None:
        """The files of the packages, **P**; ``None`` when they are not given."""
        return self.world.files

    @property
    def environment(self) -> Environment | None:
        """The environment checked for, **E**; ``None`` when it is not given."""
        return self.world.environment

    @property
    def registry(self) -> Registry | None:
        """The registry applied to, **R**; ``None`` when it is not given."""
        return self.world.registry

    @property
    def checked_at(self) -> Fraction | None:
        """The time of the check, in seconds (``instants``); ``None`` when it is not given."""
        return self.world.checked_at

    @property
    def engine(self) -> Engine | None:
        """What the engine supports, **N**; ``None`` when it is not given."""
        return self.world.engine

    def memo[T](self, key: Hashable, compute: Callable[[], T]) -> T:
        """Return the value cached under ``key``, computing it with ``compute`` the first time.

        A key is used for one kind of value only: a tuple that begins with the function that
        computes the kind of value, such as ``(scope_of, source, step)``.
        """
        if key not in self._memo:
            self._memo[key] = compute()
        # The value under a key was computed by the one function that uses that key.
        return cast("T", self._memo[key])  # pragma: no mutate - a cast does nothing at run time

    def package_of(self, manifest: Manifest) -> Package | None:
        """Return the package of ``manifest``; ``None`` when it belongs to none."""
        return self.resolver.package_of(manifest)

    def references(self, manifest: Manifest) -> tuple[Reference, ...]:
        """Return every reference and name of ``manifest``, in document order."""
        return self.memo((references, manifest.source), lambda: references(manifest.value))

    def resolve(self, manifest: Manifest, reference: Reference) -> Resolution:
        """Return what ``reference``, a reference of ``manifest``, resolves to."""
        key = (Resolver.resolve, manifest.source, reference.pointer)
        return self.memo(key, lambda: self.resolver.resolve(manifest, reference))

    def target(self, manifest: Manifest, pointer: str) -> Manifest | None:
        """Return the manifest that the reference or name at ``pointer`` of ``manifest`` names.

        ``None`` when no reference is at ``pointer`` or it does not resolve; a name without a range
        gives its highest version.
        """
        for reference in self.references(manifest):
            if reference.pointer == pointer:
                resolution = self.resolve(manifest, reference)
                return resolution.manifest if isinstance(resolution, Resolved) else None
        return None

    def file_references(self, manifest: Manifest) -> tuple[FileReference, ...]:
        """Return every file reference of ``manifest``, in document order."""
        return self.memo(
            (file_references, manifest.source), lambda: file_references(manifest.value)
        )

    def resolve_file(self, manifest: Manifest, path: str) -> FileResolution:
        """Return the file that ``path``, written in ``manifest``, names in its package.

        Only a rule that needs ``files`` may ask: without them, ``ValueError``.
        """
        if self.files is None:
            raise ValueError("the files of the packages are not given")
        return resolve_file(self.files, self.world.names, manifest.directory, manifest.root, path)

    def type_positions(self, manifest: Manifest) -> tuple[str, ...]:
        """Return the pointer of every type position of ``manifest``, in document order."""
        schemas = self.schemas
        return self.memo(
            (SchemaSet.type_positions, manifest.source),
            lambda: schemas.type_positions(manifest.value, schemas.schema_of(manifest.value)),
        )

    def type_problems(self, manifest: Manifest) -> tuple[Diagnostic, ...]:
        """Return the violations of the type profile at the type positions of ``manifest``."""
        return self.memo(
            (check_types, manifest.source),
            lambda: check_types(manifest.value, schemas=self.schemas),
        )

    def type_accepted(self, manifest: Manifest, pointer: str) -> bool:
        """Whether the type at the type position ``pointer`` of ``manifest`` is a profile schema.

        A type with a violation of the type profile at or below its position is not used: no edge
        it is a side of is checked.
        """
        return not any(
            problem.pointer == pointer or problem.pointer.startswith(pointer + "/")
            for problem in self.type_problems(manifest)
        )
