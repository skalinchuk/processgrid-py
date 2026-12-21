"""A package made ready to run: read, validated, and its references resolved to digests.

``load`` reads the directory of a package and, for each package it depends on, the directory of
that name beside it. Everything is validated together, with the files and for the environment that
the runs will have, before anything can run.

An error refuses the package (``InvalidPackageError``). What only a run can tell -
whether the engine itself can do everything that one process needs - is checked when a process is
started: ``Deployment.obstacles``.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.validity import Declared
from processgrid.core.diagnostics import Diagnostic, child, error
from processgrid.core.digests import manifest_digest
from processgrid.core.documents import Parsed, read_yaml
from processgrid.core.interpreter import Manifests, PinnedManifest
from processgrid.core.interpreter.events import RunPin, RunProcessPin
from processgrid.core.schema.types import Type
from processgrid.core.validator import (
    Context,
    Document,
    Environment,
    World,
    accept,
    discover,
    validate,
)
from processgrid.core.validator.bundling import bundled
from processgrid.core.validator.calls import declared_effects, needs_of, reachable_skills
from processgrid.core.validator.content import digest_of, normalise, referred_files
from processgrid.core.validator.extensions import MODEL_INVOKE, MODEL_PROVIDER
from processgrid.core.validator.resolve import Manifest, Resolved
from processgrid.core.validator.rules.effects import permitted
from processgrid.core.validator.values import member, spec_of, text
from processgrid.core.validator.versions import Version
from processgrid.core.validator.world import DESCRIPTOR, File
from processgrid.runtime.capture import Capture
from processgrid.runtime.directories import PathError, read_directory
from processgrid.runtime.functions import SkillCode

API_VERSION = "processgrid/v1alpha1"
DEFAULT_ENVIRONMENT = "local"
"""The name of the environment of a package that has none: it binds and forbids nothing."""

_PINNED = ("Skill", "Agent", "Process")


class InvalidPackageError(Exception):
    """A package, or a process of it, is refused before anything runs; ``diagnostics`` say why."""

    def __init__(self, message: str, diagnostics: Sequence[Diagnostic]) -> None:
        """Hold the diagnostics of severity ``error``."""
        lines = [f"{d.source or '-'}#{d.pointer}: {d.code}: {d.message}" for d in diagnostics]
        super().__init__("\n".join([message, *lines]))
        self.diagnostics: tuple[Diagnostic, ...] = tuple(diagnostics)


@dataclass(frozen=True, slots=True)
class Addition:
    """A skill written in Python: its manifest, the files it refers to, and its function."""

    manifest: JsonObject
    files: Mapping[str, bytes]
    """The files by their paths from the directory of the manifest."""
    function: SkillCode

    @property
    def skill(self) -> tuple[str, str]:
        """The name and the version of the skill."""
        metadata = member(self.manifest, "metadata")
        return str(metadata["name"]), str(metadata["version"])


@dataclass(frozen=True, slots=True)
class Content:
    """A manifest that runs may use: as it was written, with the files that its digest covers."""

    manifest: JsonObject
    files: Mapping[str, bytes]
    digest: str
    function: SkillCode | None = None
    """The function of a skill that was added from Python."""

    def is_intact(self) -> bool:
        """Whether the content still has the digest that runs pin."""
        return manifest_digest(self.manifest, self.files) == self.digest

    def text(self, value: JsonValue) -> str:
        """Return the text that ``value`` is, or that the file it refers to holds."""
        if isinstance(value, dict):
            return self.files[normalise(str(value["file"]))].decode()
        return str(value)


type Bindings = Mapping[str, Manifest]
"""The ``Connection`` manifest that each local name stands for."""


def bind(element: JsonObject, names: Iterable[str], bindings: Bindings) -> dict[str, Manifest]:
    """Return what the local ``names`` of the skill that ``element`` calls stand for.

    ``bindings`` are those of the composite skill that holds the element.
    """
    mapping = member(element, "connections")
    found = {name: str(mapping.get(name, name)) for name in names}
    return {name: bindings[own] for name, own in found.items() if own in bindings}


type Identity = tuple[str, str, str, str]
"""The kind, package, name and version of a manifest."""


def _pinned_identity(pinned: PinnedManifest) -> Identity:
    metadata = member(pinned.manifest, "metadata")
    kind, name, version = pinned.manifest["kind"], metadata["name"], metadata["version"]
    return str(kind), pinned.package, str(name), str(version)


@dataclass(frozen=True)
class Support:
    """What the engine can do, as ``Deployment.obstacles`` asks."""

    runs: Callable[[str, str], bool]
    """Whether an executor runs the skill of this package and name."""
    serves: Callable[[str], bool]
    """Whether a model provider of this name is reached."""
    secret: Callable[[str], Awaitable[str | None]]
    """The value of a secret, by its full name."""
    replays: Callable[[str, str], bool] = lambda _package, _name: False
    """Whether the executor of this skill gives back recorded results, and needs no connection."""


@dataclass(frozen=True)
class Deployment:
    """A validated package with those it depends on, and the environment its runs have."""

    name: str
    """The name of the package."""
    context: Context
    environment: Manifest
    contents: Mapping[Identity, Content]
    pinned: tuple[PinnedManifest, ...]
    """What runs may use, as the interpreter reads it."""
    manifests: Manifests
    _packages: Mapping[str, str] = field(repr=False)
    """The name of each package by its root."""

    # --- The environment ---------------------------------------------------------------------

    @cached_property
    def bindings(self) -> Bindings:
        """The connections that the environment binds."""
        found: dict[str, Manifest] = {}
        for local in member(spec_of(self.environment), "connections"):
            pointer = child(child("/spec/connections", local), "connection")
            target = self.context.target(self.environment, pointer)
            if target is not None:
                found[local] = target
        return found

    @cached_property
    def capture(self) -> Capture:
        """The payload capture of the environment."""
        modes = member(spec_of(self.environment), "payloadCapture")
        # The schema admits no other mode.
        return Capture(**modes)  # type: ignore[arg-type]

    @cached_property
    def principals(self) -> frozenset[str] | None:
        """The principals that exist, ``None`` when the environment does not list them."""
        listed = spec_of(self.environment).get("principals")
        return frozenset(map(str, listed)) if isinstance(listed, list) else None

    def secret_name(self, name: str) -> str | None:
        """Return the name of a secret in the store, ``None`` without a store."""
        store = member(spec_of(self.environment), "secretStore")
        prefix = store.get("prefix")
        if not store:
            return None
        return name if prefix is None else f"{prefix}/{name}"

    # --- Manifests ---------------------------------------------------------------------------

    def identity(self, manifest: Manifest) -> Identity:
        """Return the identity of ``manifest``, one of the packages of the deployment."""
        package = self._packages[str(manifest.root)]
        return manifest.kind, package, manifest.name, str(manifest.version)

    def content(self, pin: RunPin) -> Content:
        """Return the content that ``pin`` names."""
        return self.contents[pin.kind, pin.package, pin.name, pin.version]

    def processes(self, name: str) -> list[Manifest]:
        """Return the processes of the package that are called ``name``, the oldest first."""
        found = [
            m
            for m in self.context.manifests
            if m.kind == "Process" and m.name == name and self.identity(m)[1] == self.name
        ]
        return sorted(found, key=_precedence)

    def admits_input(self, process: Manifest, value: JsonValue) -> bool:
        """Whether ``value`` is valid against the input type of ``process``."""
        identity = self.identity(process)
        # The type as the interpreter reads it: a document of its own that needs no file.
        pinned = next(p for p in self.pinned if _pinned_identity(p) == identity)
        return Declared(Type(Type(pinned.manifest, "/spec/input").schema)).admits(value)

    def process_pin(self, process: Manifest) -> RunProcessPin:
        """Return the pin of ``process``, which a run starts with."""
        _, package, name, version = identity = self.identity(process)
        digest = self.contents[identity].digest
        return RunProcessPin(package=package, name=name, version=version, digest=digest)

    def resolutions(self, process: Manifest) -> list[JsonObject]:
        """Return every reference that a run of ``process`` can reach, resolved (``I-RUN-1``)."""
        found: dict[tuple[str, str, str], JsonObject] = {}
        seen = {process.source}
        waiting = [process]
        for manifest in waiting:
            writer = self.identity(manifest)[1]
            for reference in self.context.references(manifest):
                resolution = self.context.resolve(manifest, reference)
                # Every reference of a valid package resolves.
                assert isinstance(resolution, Resolved)  # noqa: S101 - see above
                target = resolution.manifest
                kind, package, name, version = identity = self.identity(target)
                found[writer, reference.text, kind] = {
                    "from": writer,
                    "reference": reference.text,
                    "kind": kind,
                    "package": package,
                    "name": name,
                    "version": version,
                    "digest": self.contents[identity].digest,
                }
                if target.source not in seen:
                    seen.add(target.source)
                    waiting.append(target)
        return list(found.values())

    # --- What one process needs --------------------------------------------------------------

    async def obstacles(self, process: Manifest, support: Support) -> list[Diagnostic]:
        """Return why this engine cannot run ``process`` in the environment, if it cannot.

        The diagnostics have the codes of static validation for the same findings. Only what the
        process reaches is looked at: another process of the package may need what is not there.
        """
        found = [*self._code(process, support), *self._effects(process)]
        found += self._connections(process, support)
        needed: dict[tuple[str, str], str] = {}
        for connection, pointer, secret in self._secrets(process, self.bindings, support, set()):
            needed[connection.source, pointer] = secret
        for (source, pointer), secret in needed.items():
            full = self.secret_name(secret)
            if full is None or await support.secret(full) is None:
                message = f"The secret '{secret}' does not exist in the store of the environment."
                found.append(error("PGV041", pointer, message, source=source))
        return found

    def _executed(self, skill: Manifest, support: Support) -> bool:
        _, package, name, _ = self.identity(skill)
        return support.runs(package, name)

    def _replayed(self, manifest: Manifest, support: Support) -> bool:
        _, package, name, _ = self.identity(manifest)
        return manifest.kind == "Skill" and support.replays(package, name)

    def _code(self, process: Manifest, support: Support) -> Iterator[Diagnostic]:
        for skill in reachable_skills(self.context, process):
            code = member(spec_of(skill), "implementation")
            if code.get("kind") not in ("code", "remote") or self._executed(skill, support):
                continue
            at = "/spec/implementation"
            if code.get("kind") == "remote":
                message = "This engine calls no remote skills."
            elif code.get("runtime") != "python":
                at += "/runtime"
                message = f"The runtime '{code.get('runtime')}' is not supported by this engine."
            elif "artifact" in code:
                at += "/artifact"
                message = "This engine runs the code of source files only, not of artifacts."
            else:
                continue
            yield error("PGV091", at, message, source=skill.source)

    def _effects(self, process: Manifest) -> Iterator[Diagnostic]:
        reached = [process, *self._called(process)]
        for manifest in reached:
            effects = declared_effects(manifest) if manifest.kind == "Skill" else []
            effects += [MODEL_INVOKE] if manifest.kind == "Agent" else []
            for effect in effects:
                if not permitted(self.environment, effect):
                    message = (
                        f"'{manifest.name}', reachable from '{process.name}', has the effect"
                        f" '{effect}', which the environment does not permit."
                    )
                    yield error("PGV054", "/spec/effects", message, source=self.environment.source)

    def _called(self, process: Manifest) -> Iterator[Manifest]:
        """Yield everything that ``process`` reaches, each once."""
        seen = {process.source}
        waiting = [process]
        for manifest in waiting:
            for reference in self.context.references(manifest):
                target = self.context.target(manifest, reference.pointer)
                if target is not None and target.source not in seen:
                    seen.add(target.source)
                    waiting.append(target)
                    yield target

    def _connections(self, process: Manifest, support: Support) -> Iterator[Diagnostic]:
        seen: set[tuple[str, bool]] = set()
        source = self.environment.source
        for need in needs_of(self.context, process).needs:
            # An executor is given the connections too, but calls a model by itself.
            executed = need.manifest.kind == "Skill" and self._executed(need.manifest, support)
            if (need.name, executed) in seen or self._replayed(need.manifest, support):
                continue
            seen.add((need.name, executed))
            at = child("/spec/connections", need.name)
            bound = self.bindings.get(need.name)
            if bound is None or spec_of(bound).get("type") != need.type:
                what = "is not bound" if bound is None else "is bound to one of another type"
                message = (
                    f"The connection '{need.name}' of the type '{need.type}', which"
                    f" '{need.manifest.name}' needs, {what} in the environment."
                )
                yield error("PGV047", "/spec" if bound is None else at, message, source=source)
            elif need.type == MODEL_PROVIDER and not executed:
                provider = text(member(spec_of(bound), "configuration"), "provider")
                if not support.serves(str(provider)):
                    message = f"The provider '{provider}' is not known to this engine."
                    pointer = "/spec/configuration/provider"
                    yield error("PGV042", pointer, message, source=bound.source)

    def _secrets(
        self, manifest: Manifest, bindings: Bindings, support: Support, seen: set[str]
    ) -> Iterator[tuple[Manifest, str, str]]:
        """Yield the secrets that code and executors are given: where each is named."""
        if self._replayed(manifest, support):
            return
        implementation = member(spec_of(manifest), "implementation")
        executed = manifest.kind == "Skill" and self._executed(manifest, support)
        if executed or implementation.get("kind") == "code":
            for name in member(spec_of(manifest), "connections"):
                for key, secret in connection_secrets(bindings.get(name)):
                    yield bindings[name], child(child("/spec/secrets", key), "secret"), secret
            return
        if manifest.source in seen:
            return
        for reference in self.context.references(manifest):
            target = self.context.target(manifest, reference.pointer)
            if target is None:
                continue
            inner = bindings
            if manifest.kind == "Skill":
                element = element_at(manifest, reference.pointer)
                inner = bind(element, needs_of(self.context, target).names(), bindings)
            yield from self._secrets(target, inner, support, seen | {manifest.source})


def element_at(skill: Manifest, pointer: str) -> JsonObject:
    """Return the element of the composite ``skill`` whose ``uses`` is at ``pointer``."""
    steps = member(spec_of(skill), "implementation").get("steps")
    element = steps[int(pointer.split("/")[4])] if isinstance(steps, list) else None
    return element if isinstance(element, dict) else {}


def connection_secrets(connection: Manifest | None) -> Iterator[tuple[str, str]]:
    """Yield the secrets of ``connection``: the name its type gives each, and that of the secret."""
    secrets = {} if connection is None else member(spec_of(connection), "secrets")
    for name in secrets:
        yield name, str(member(secrets, name)["secret"])


def _precedence(manifest: Manifest) -> tuple[object, ...]:
    version = manifest.version
    return version.key() if isinstance(version, Version) else ()


# --- Loading -------------------------------------------------------------------------------------


def _descriptor(files: Mapping[str, File]) -> JsonObject:
    """Return the data of the descriptor, as far as it can be read: validation reports the rest."""
    content = files.get(DESCRIPTOR)
    reading = read_yaml(content) if isinstance(content, bytes) else None
    value = reading.value if isinstance(reading, Parsed) else None
    return value if isinstance(value, dict) else {}


type _Packages = dict[str, tuple[dict[str, File], frozenset[str]]]


def _read(directory: Path) -> _Packages:
    """Read the package at ``directory`` and those it leads to, beside it, by their directories."""
    root = directory.resolve()
    if not root.is_dir():
        raise PathError(f"{directory} is not a directory")
    found: _Packages = {root.name: read_directory(root)}
    if DESCRIPTOR not in found[root.name][0]:
        raise PathError(f"the directory {directory} is not a package: it has no {DESCRIPTOR}")
    waiting = [root.name]
    for name in waiting:
        for wanted in member(member(_descriptor(found[name][0]), "spec"), "dependencies"):
            beside = root.parent / wanted
            # Validation reports a dependency that is not there.
            if wanted not in found and (beside / DESCRIPTOR).is_file():
                found[wanted] = read_directory(beside)
                waiting.append(wanted)
    return found


def _environment(packages: _Packages, root: str, wanted: str | None) -> tuple[str, Document | None]:
    """Return the name of the environment, and a document for it when the package has none."""
    contents = {name: files for name, (files, _) in packages.items() if name == root}
    context, _ = accept(World.from_packages(contents), _spec.schema_set())
    names = sorted(m.name for m in context.manifests if m.kind == "Environment")
    if wanted is None and len(names) > 1:
        raise PathError(f"the package has several environments, name one of: {', '.join(names)}")
    if wanted is not None and wanted not in names:
        raise PathError(f"the package has no environment '{wanted}'")
    if names:
        return wanted or names[0], None
    metadata: JsonObject = {"name": DEFAULT_ENVIRONMENT}
    value: JsonObject = {
        "apiVersion": API_VERSION,
        "kind": "Environment",
        "metadata": metadata,
        "spec": {},
    }
    return DEFAULT_ENVIRONMENT, Document(f"{root}/(engine)/environment.yaml", Parsed(value))


def _refuse(diagnostics: Iterable[Diagnostic], what: str) -> None:
    errors = [found for found in diagnostics if found.severity == "error"]
    if errors:
        raise InvalidPackageError(f"{what} is not valid", errors)


def _accepted(
    packages: _Packages, root: str, wanted: str | None, additions: Sequence[Addition]
) -> tuple[Context, str]:
    """Return the context of the packages once they are found valid, and the environment."""
    name, document = _environment(packages, root, wanted)
    world = World.from_packages(
        {each: files for each, (files, _) in packages.items()},
        environment=Environment(name, package=root),
        directories={each: below for each, (_, below) in packages.items()},
    )
    documents = [*world.documents, *([document] if document else [])]
    files = dict(world.files or {})
    for number, addition in enumerate(additions, start=1):
        # The digest keys a file by its path from the manifest, so the directory is not part of it.
        # Each has its own: validation refuses two of one name and version.
        folder = f"{root}/(python)/{number}-{addition.skill[0]}"
        documents.append(Document(f"{folder}/skill.yaml", Parsed(addition.manifest)))
        files.update({f"{folder}/{path}": content for path, content in addition.files.items()})
    world = replace(world, documents=tuple(documents), files=files)
    context, _ = accept(world, _spec.schema_set())
    # A package it depends on may have an environment of the same name.
    checked = next(
        m for m in context.manifests if m.kind == "Environment" and (m.root, m.name) == (root, name)
    )
    # What a process needs of the secret store is checked when it is started, and principals that
    # the environment does not list are known to nobody here.
    skipped = {"PGV041"}
    if "principals" not in spec_of(checked):
        skipped |= {"PGV105", "PGV122"}
    rules = [rule for rule in discover() if rule.code not in skipped]
    _refuse(validate(world, context.schemas, rules), f"the package in {root}")
    return context, checked.source


def _loaded(packages: _Packages, root: str, context: Context, environment: str) -> Deployment:
    # Every type of a valid package may be used, so none refers to a file any more.
    values = {m.source: bundled(context, m) for m in context.manifests}
    names = {str(m.root): m.name for m in context.manifests if m.kind == "Package"}
    pinned: list[PinnedManifest] = []
    contents: dict[Identity, Content] = {}
    for manifest in context.manifests:
        if manifest.kind not in _PINNED:
            continue
        package = names[str(manifest.root)]
        files, digest = referred_files(context, manifest), digest_of(context, manifest)
        # A valid manifest has every file, and every number of it has a canonical form (PGV058).
        assert files is not None  # noqa: S101 - see above
        assert digest is not None  # noqa: S101 - see above
        identity = (manifest.kind, package, manifest.name, str(manifest.version))
        contents[identity] = Content(manifest.value, files, digest)
        pinned.append(PinnedManifest(package, values[manifest.source]))
    found = next(m for m in context.manifests if m.source == environment)
    manifests = Manifests(pinned, context.schemas)
    return Deployment(
        names[root], context, found, contents, tuple(pinned), manifests, _packages=names
    )


def _load(directory: Path, wanted: str | None, additions: Sequence[Addition]) -> Deployment:
    packages = _read(directory)
    root = next(iter(packages))
    try:
        context, environment = _accepted(packages, root, wanted, additions)
    except ValueError as problem:
        # The descriptor is a link that leads nowhere, or a manifest of another kind.
        raise PathError(str(problem)) from problem
    found = _loaded(packages, root, context, environment)
    functions = {addition.skill: addition.function for addition in additions}
    contents = {
        identity: replace(content, function=functions[identity[2:]])
        if identity[:2] == ("Skill", found.name) and identity[2:] in functions
        else content
        for identity, content in found.contents.items()
    }
    return replace(found, contents=contents)


async def load(
    directory: Path, *, environment: str | None = None, additions: Sequence[Addition] = ()
) -> Deployment:
    """Return the package at ``directory``, ready to run in ``environment``.

    ``additions`` are skills written in Python, which the manifests of the package see as skills of
    the package. ``environment`` names one of the package; it may be left out when there is one, or
    none. ``PathError`` when there is no package to read, ``InvalidPackageError`` when it is not
    valid.
    """
    return await asyncio.to_thread(_load, directory, environment, additions)
