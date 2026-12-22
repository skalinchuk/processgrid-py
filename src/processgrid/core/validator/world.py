"""The world of static validation: every input of it, as values; nothing is read from disk here.

The specification's "What is checked, and against what" names the inputs: **M**, the manifests
checked together; **P**, the files of their packages; **E**, an environment; **R**, a registry; and
the time of the check. A ``World`` holds them:

- ``documents``: every document of manifests by its name, the ``source`` of its diagnostics. A
  document is either the bytes of a file, which validation reads (and may find unreadable), or data
  already read (``Parsed``), such as a manifest embedded in a conformance case.
- ``files``: the files of the packages by name, the bytes of a regular file or a ``Link``; ``None``
  when **P** is not given. Given, it is the whole of **P**: a file that is neither in it nor a
  document does not exist. It says nothing of a document ``outside`` every package, whose files are
  never given (``World.files_for``).
- ``directories``: the directories of the packages by name, those without a file included. They are
  no files of a package, so no digest covers them; they only tell that a path exists.
- ``environment``, ``registry``, ``now``: the contexts **E**, **R** and the time, each ``None`` when
  it is not given. A rule that needs a context that is not given is not checked. The time is given
  as a ``datetime`` in ``now`` or exactly in ``instant``; ``World.checked_at`` is either.
- ``engine``: the context **N**, what the engine that embeds the core supports (``Engine``);
  ``None`` when it is not given. The core states no support of its own: which runtimes of code run,
  which providers of models are reached and which currencies cost is accounted in are decided by
  the executors and adapters that the embedding runtime is given, so it is that runtime that says.

Names are relative paths with ``/`` between segments; they say which package a document or file
belongs to. A ``Package`` manifest named ``processgrid.yaml``, or ending in ``/processgrid.yaml``,
is the descriptor of a package whose root is the directory of that name (``nearest_root``), unless
it lies inside another package: "a package does not contain another", so it is a file of the
package around it, a ``Package`` manifest that is not the descriptor (``PGV065``), and the files
beside it belong to that package too (``World.package_roots``). ``outside`` names the documents
that a caller gives apart from every package: they belong to none, whatever their names say
(``World.package_of``). ``roots`` names the roots of the packages when a caller says which
directories are packages: each is one whatever its descriptor holds, and no other directory is.

Two constructors build a world from what a caller has: ``World.from_case`` from the ``given`` of a
validation case of the conformance suite, and ``World.from_packages`` from the contents of package
directories that a caller has read, as bytes. Either decides which files are files of manifests by
"The manifests of a package": every ``.yaml`` or ``.yml`` file where the descriptor's
``manifests`` list looks, or anywhere in the package without that list, and a file the list names
by its own path. A file with a segment of its path that begins with ``.`` is not a file of the
package ("The digest of a package"), so it is never one of its manifests.
"""

import base64
import binascii
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, Reading, read_document, read_json, read_yaml
from processgrid.core.validator.instants import instant, instant_of

DESCRIPTOR = "processgrid.yaml"
"""The name of the descriptor of a package, at its root."""

CONTAINED_KINDS = frozenset(
    {"Skill", "Agent", "Process", "Trigger", "Connection", "Environment", "EvalSuite", "Policy"}
)
"""The kinds of the manifests of a package: every kind but that of its descriptor."""

MANIFEST_SUFFIXES = (".yaml", ".yml")
"""The suffixes of the files found as manifests when a directory is searched."""


@dataclass(frozen=True, slots=True)
class Link:
    """A symbolic link of a package, to the path ``target`` as it is written."""

    target: str


type File = bytes | Link
"""A file of a package: the bytes of a regular file, or a symbolic link."""


@dataclass(frozen=True, slots=True)
class Document:
    """A document of manifests: its name, and its bytes or the data already read from it."""

    name: str
    content: bytes | Parsed

    def read(self) -> Reading:
        """Return the document read: JSON when its name ends in ``.json``, YAML otherwise."""
        if isinstance(self.content, Parsed):
            return self.content
        if self.name.endswith(".json"):
            return read_json(self.content, source=self.name)
        return read_yaml(self.content, source=self.name)


@dataclass(frozen=True, slots=True)
class Environment:
    """The context **E**: the environment checked for, its secrets and its principals.

    Environments of several packages may have one name. ``package`` is the root of the package
    whose environment is meant; with ``None`` every environment of the name is.
    """

    name: str
    secrets: frozenset[str] = frozenset()
    principals: frozenset[str] = frozenset()
    package: str | None = None

    def names(self, name: str, root: str | None) -> bool:
        """Whether the environment ``name`` of the package at ``root`` is the one meant."""
        return name == self.name and self.package in (None, root)


@dataclass(frozen=True, slots=True)
class Engine:
    """The context **N**: what the engine supports, as names written as the manifests write them.

    ``runtimes`` are the runtimes of code implementations it runs (``python``, ``typescript``, …),
    ``providers`` the providers of models its ``model-provider`` connections may name, and
    ``currencies`` the ISO 4217 codes it accounts cost in. An empty set supports nothing.
    """

    runtimes: frozenset[str] = frozenset()
    providers: frozenset[str] = frozenset()
    currencies: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class RegisteredVersion:
    """A version applied to the registry before: its manifest and its state."""

    manifest: JsonValue
    state: str


@dataclass(frozen=True, slots=True)
class Transition:
    """A requested change of the state of one version, after the manifests are applied."""

    kind: str
    name: str
    version: str
    to: str


@dataclass(frozen=True, slots=True)
class Registry:
    """The context **R**: the versions applied before, and an optional transition."""

    versions: tuple[RegisteredVersion, ...] = ()
    transition: Transition | None = None


def nearest_root(name: str, roots: frozenset[str]) -> str | None:
    """Return the root of the package ``name`` belongs to: the nearest of ``roots`` above it.

    A root is a directory, ``""`` for the top; ``None`` when no root lies above the name. A name
    that climbs out of the top (its first segment is ``..``) or starts at the root of the file
    system (with ``/``) is not below the top, so never in the package at ``""``.
    """
    parts = name.split("/")
    for end in range(len(parts) - 1, 0, -1):
        directory = "/".join(parts[:end])
        # The first segment of a name that starts with / is empty, and no root of the top.
        if directory and directory in roots:
            return directory
    return "" if "" in roots and parts[0] not in ("..", "") else None


def root_of(name: str) -> str:
    """Return the root that the descriptor named ``name`` stands for."""
    return name[: -len(DESCRIPTOR)].rstrip("/")


def is_descriptor_name(name: str) -> bool:
    """Whether ``name`` is the name a descriptor of a package has."""
    return name == DESCRIPTOR or name.endswith("/" + DESCRIPTOR)


def listed_paths(descriptor: JsonValue) -> tuple[str, ...] | None:
    """Return the paths of ``manifests`` of a descriptor's data; ``None`` when it lists none."""
    spec = descriptor.get("spec") if isinstance(descriptor, dict) else None
    listed = spec.get("manifests") if isinstance(spec, dict) else None
    if not isinstance(listed, list):
        return None
    return tuple(path for path in listed if isinstance(path, str))


def _other_kind(descriptor: JsonValue) -> str | None:
    """Return the kind of a descriptor's data when it is the kind of another manifest."""
    kind = descriptor.get("kind") if isinstance(descriptor, dict) else None
    return kind if isinstance(kind, str) and kind in CONTAINED_KINDS else None


def is_manifest_file(relative: str, listed: tuple[str, ...] | None) -> bool:
    """Whether the file at ``relative`` from its package's root is a file of manifests.

    ``listed`` is the ``manifests`` of the descriptor, ``None`` when it lists none: then every
    ``.yaml`` and ``.yml`` file of the package is one, the descriptor aside.
    """
    if any(segment.startswith(".") for segment in relative.split("/")):
        # A hidden file is not a file of the package, so not one of its manifests either.
        return False
    found = relative.endswith(MANIFEST_SUFFIXES)
    if listed is None:
        return found and relative != DESCRIPTOR
    return any(relative == path or (found and relative.startswith(path + "/")) for path in listed)


def _climb(directory: list[str], target: str) -> list[str] | None:
    """Return the segments that ``target`` leads to from ``directory``; ``None`` if it leaves."""
    if target.startswith("/"):
        return None
    segments = list(directory)
    for segment in target.split("/"):
        if segment == "..":
            if not segments:
                return None
            segments.pop()
        elif segment not in ("", "."):
            segments.append(segment)
    return segments


def followed(contents: Mapping[str, File], relative: str) -> bytes | None:
    """Return the bytes of the regular file at ``relative`` among the files of a package.

    A symbolic link is followed, as written from the directory that holds it, while it stays inside
    the package. ``None`` when there is no such file, or the path leads outside the package, to a
    directory, to nothing or round a cycle of links. A link through a directory that is itself a
    link is not followed: such a path leads to no file of ``contents``.
    """
    name = relative
    # Each step but the last passes a link of ``contents`` and the last reads a file of it: a path
    # that takes more steps than there are entries passes a link twice, round a cycle.
    for _ in range(len(contents)):
        content = contents.get(name)
        if not isinstance(content, Link):
            return content
        segments = _climb(name.split("/")[:-1], content.target)
        if segments is None:
            return None
        name = "/".join(segments)
    return None


def _relative(name: str, root: str | None) -> str:
    return name[len(root) + 1 :] if root else name


def _file(content: JsonValue, name: str) -> File:
    if isinstance(content, str):
        return content.encode()
    if isinstance(content, dict) and content.get("type") == "bytes":
        try:
            return base64.b64decode(str(content.get("base64")), validate=True)
        except binascii.Error as error:
            raise ValueError(f"the file {name} is not base64: {error}") from error
    if isinstance(content, dict) and content.get("type") == "link":
        return Link(str(content.get("target")))
    raise ValueError(f"the file {name} is not text, bytes or a link")


def _kind(value: JsonValue) -> JsonValue:
    return value.get("kind") if isinstance(value, dict) else None


def _descriptor_files(
    files: Mapping[str, File], listed: dict[str, tuple[str, ...] | None]
) -> list[Document]:
    """Return the files named as a descriptor that are files of manifests, the outer ones first.

    Such a file is a manifest as an embedded one is. When it lies in no package and is read as a
    ``Package``, or cannot be read, it is the descriptor of its package: its ``manifests`` (none
    when it cannot be read) are added to ``listed`` by its root, so that they decide which files
    below it are manifests, and a package it contains is one no longer (``_outermost``). Whether it
    is itself a file of manifests is decided by the package around it, so the files nearer the top
    are read first.
    """
    found: list[Document] = []
    named = [name for name in files if is_descriptor_name(name)]
    for name in sorted(named, key=lambda name: name.count("/")):
        content = files[name]
        root = nearest_root(name, frozenset(listed))
        paths = None if root is None else listed[root]
        relative = _relative(name, root)
        # Only the file at the top of a case without a descriptor around it is named as the
        # descriptor relative to its package: it is a manifest as any other file there.
        if not isinstance(content, bytes) or not (
            relative == DESCRIPTOR or is_manifest_file(relative, paths)
        ):
            continue
        document = Document(name, content)
        found.append(document)
        reading = document.read()
        if root is not None:
            # A package does not contain another: this is a file of the package around it.
            continue
        if not isinstance(reading, Parsed):
            listed[root_of(name)] = None
        elif _kind(reading.value) == "Package":
            listed[root_of(name)] = listed_paths(reading.value)
        else:
            continue
        kept = _outermost(listed)
        listed.clear()
        listed.update(kept)
    return found


def _outermost(
    listed: Mapping[str, tuple[str, ...] | None],
) -> dict[str, tuple[str, ...] | None]:
    """Return the packages of ``listed`` inside no other: a package does not contain another."""
    roots = frozenset(listed)
    return {
        root: paths
        for root, paths in listed.items()
        # The descriptor at the top is named "/processgrid.yaml" here, which lies below no root.
        if nearest_root(f"{root}/{DESCRIPTOR}", roots - {root}) is None
    }


def _object(value: JsonValue, what: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError(f"{what} is not an object")
    return value


def _strings(value: JsonValue) -> frozenset[str]:
    return frozenset(str(item) for item in value) if isinstance(value, list) else frozenset()


def _environment(value: JsonValue) -> Environment:
    data = _object(value, "the environment")
    return Environment(
        str(data["name"]), _strings(data.get("secrets")), _strings(data.get("principals"))
    )


def _registry(value: JsonValue) -> Registry:
    data = _object(value, "the registry")
    versions = data.get("versions")
    entries = [
        _object(item, "a version") for item in (versions if isinstance(versions, list) else [])
    ]
    transition = data.get("transition")
    requested = None
    if transition is not None:
        change = _object(transition, "the transition")
        requested = Transition(
            *(str(change[member]) for member in ("kind", "name", "version", "to"))
        )
    return Registry(
        tuple(
            RegisteredVersion(entry.get("manifest"), str(entry.get("state"))) for entry in entries
        ),
        requested,
    )


@dataclass(frozen=True)
class World:
    """The inputs of static validation (see the module)."""

    documents: tuple[Document, ...]
    files: Mapping[str, File] | None = None
    environment: Environment | None = None
    registry: Registry | None = None
    now: datetime | None = None
    engine: Engine | None = None
    outside: frozenset[str] = frozenset()
    """The names of the documents that lie in no package, whatever their names say."""
    roots: frozenset[str] | None = None
    """The roots of the packages; ``None`` when the names of the descriptors say them."""
    directories: frozenset[str] = frozenset()
    """The names of the directories of the packages."""
    instant: Fraction | None = None
    """The time of the check in seconds since 1970 UTC, given in place of ``now``."""
    names: frozenset[str] = field(init=False, repr=False, compare=False)
    """The names of the documents."""

    def __post_init__(self) -> None:
        """Refuse two documents of one name, and a time of the check given twice."""
        if self.now is not None and self.instant is not None:
            raise ValueError("the time of the check is given both as now and as instant")
        names = [document.name for document in self.documents]
        if len(set(names)) != len(names):
            raise ValueError("two documents have the same name")
        object.__setattr__(self, "names", frozenset(names))

    @property
    def checked_at(self) -> Fraction | None:
        """The time of the check in seconds since 1970 UTC; ``None`` when it is not given."""
        return self.instant if self.now is None else instant_of(self.now)

    def files_for(self, name: str) -> Mapping[str, File] | None:
        """Return the files the document ``name`` may refer to; ``None`` when they are not given.

        The files are those of packages, so they are not given for a document outside every one.
        """
        return None if name in self.outside else self.files

    def package_roots(self, descriptors: Iterable[str]) -> frozenset[str]:
        """Return ``roots`` when given, else the roots that the names of the descriptors say.

        ``descriptors`` are the names of the documents that are ``Package`` manifests or cannot be
        read; those named as a descriptor describe a package at their directory. A document outside
        every package describes none. A descriptor inside another package is a file of that
        package, not the root of one: a package does not contain another.
        """
        if self.roots is not None:
            return self.roots
        names = [
            name for name in descriptors if is_descriptor_name(name) and name not in self.outside
        ]
        candidates = frozenset(root_of(name) for name in names)
        return frozenset(
            root_of(name)
            for name in names
            if nearest_root(name, candidates - {root_of(name)}) is None
        )

    def package_of(self, name: str, roots: frozenset[str]) -> str | None:
        """Return the root of the package the document ``name`` belongs to, among ``roots``.

        ``None`` for a document outside every package, and for one that no root lies above.
        """
        return None if name in self.outside else nearest_root(name, roots)

    @classmethod
    def from_case(cls, given: JsonObject) -> "World":
        """Return the world of the ``given`` of a validation case of the conformance suite.

        A ``given`` that the case format rejects is a defect of the caller: ``ValueError``.
        """
        manifests = _object(given.get("manifests"), "the manifests")
        documents = [Document(name, Parsed(value)) for name, value in manifests.items()]
        listed = _outermost(
            {
                root_of(name): listed_paths(value)
                for name, value in manifests.items()
                if is_descriptor_name(name) and _kind(value) == "Package"
            }
        )
        files: dict[str, File] | None = None
        if "files" in given:
            files = {
                name: _file(content, name)
                for name, content in _object(given["files"], "the files").items()
            }
            for name in files:
                if name in manifests:
                    raise ValueError(f"the file {name} is also the name of an embedded manifest")
            documents += _descriptor_files(files, listed)
            for name, content in files.items():
                root = nearest_root(name, frozenset(listed))
                paths = None if root is None else listed[root]
                relative = _relative(name, root)
                if (
                    isinstance(content, bytes)
                    and not is_descriptor_name(name)
                    and is_manifest_file(relative, paths)
                ):
                    documents.append(Document(name, content))
        return cls(
            tuple(documents),
            files,
            _environment(given["environment"]) if "environment" in given else None,
            _registry(given["registry"]) if "registry" in given else None,
            instant=instant(str(given["now"])) if "now" in given else None,
        )

    @classmethod
    def from_packages(  # noqa: PLR0913 - the packages, the contexts and what lies beside files
        cls,
        packages: Mapping[str, Mapping[str, File]],
        *,
        environment: Environment | None = None,
        registry: Registry | None = None,
        now: datetime | None = None,
        engine: Engine | None = None,
        outside: Iterable[Document] = (),
        directories: Mapping[str, Iterable[str]] | None = None,
    ) -> "World":
        """Return the world of package directories, by the name of each root and its files.

        Each package maps the path of every file under its root, relative to the root, to its
        content. The files are the whole of **P**; the documents are the descriptor and every file
        of manifests that the descriptor's ``manifests`` makes one, then the documents ``outside``
        every package, which belong to none whatever their names. ``directories`` maps the root of a
        package to the paths of the directories under it, an empty one included.

        The descriptor is read from the regular file ``processgrid.yaml`` at the root, or from the
        regular file of the package a symbolic link there leads to (``followed``); the link stays a
        file of the package, which ``PGV072`` reports. A package without a descriptor that can be
        read so, or whose descriptor is a manifest of another kind, cannot be validated as one:
        ``ValueError``. A descriptor of no kind, or of none of the specification's, is the rejected
        descriptor of its package, whose other manifests stay manifests of that package.
        """
        documents: list[Document] = []
        files: dict[str, File] = {}
        for root, contents in packages.items():
            named = f"{root}/{DESCRIPTOR}" if root else DESCRIPTOR
            descriptor = followed(contents, DESCRIPTOR)
            if descriptor is None:
                raise ValueError(
                    f"the descriptor {named} is neither a regular file of the package nor a"
                    " symbolic link to one inside it"
                )
            documents.append(Document(named, descriptor))
            reading = read_document(descriptor)
            value = reading.value if isinstance(reading, Parsed) else None
            other = _other_kind(value)
            if other is not None:
                raise ValueError(
                    f"the descriptor {named} is a manifest of the kind {other}, not a Package"
                )
            paths = listed_paths(value)
            for relative, content in contents.items():
                name = f"{root}/{relative}" if root else relative
                files[name] = content
                manifest = relative != DESCRIPTOR and is_manifest_file(relative, paths)
                if isinstance(content, bytes) and manifest:
                    documents.append(Document(name, content))
        loose = tuple(outside)
        return cls(
            (*documents, *loose),
            files,
            environment,
            registry,
            now,
            engine,
            frozenset(document.name for document in loose),
            frozenset(packages),
            frozenset(
                f"{root}/{relative}" if root else relative
                for root, found in (directories or {}).items()
                for relative in found
            ),
        )
