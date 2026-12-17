"""The manifests of a run, and the references they make, resolved through the run's pins.

``Manifests`` holds the pinned manifests, each with the package that holds it (``I-DECIDE-1``). It
is made once and serves every call for the runs that use them: what it keeps is computed from the
manifests alone. ``Manifests.program`` gives the ``Program`` of a run, its process and everything
the process reaches, by the pins of its ``run.started``:

- a manifest is found by the kind, package, name and version of a pin (``I-DECIDE-5``); no digest
  is computed, because the engine guarantees the content;
- a reference is resolved to the resolution whose ``from`` is the package of the manifest that
  writes it, whose ``reference`` is the reference as written and whose kind its position allows
  (``I-RUN-2``), and never by a version range;
- the types of the scopes are those of static validation (``processgrid.core.validator.scope``),
  with those resolutions in place of its own.

Manifests that do not pass static validation, and pins that do not match the manifests, are outside
the contract (``I-DECIDE-6``): where that is noticed, the answer is ``ValueError``, never a
decision. It is ``UnusableManifestError`` for a type or an expression that cannot be used; that is
also the answer for a type that refers to a schema file, which the interpreter is not given.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.validity import Declared
from processgrid.core.interpreter.events import (
    EventRunStarted,
    RunPin,
    RunProcessPin,
    RunResolution,
)
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import SchemaSet
from processgrid.core.validator.calls import effects_of
from processgrid.core.validator.checked import Variables
from processgrid.core.validator.context import Accepted, Context
from processgrid.core.validator.graphs import Step
from processgrid.core.validator.positions import Reference
from processgrid.core.validator.resolve import Manifest, Resolved
from processgrid.core.validator.scope import ProcessScope, declared, signature
from processgrid.core.validator.values import member, text
from processgrid.core.validator.versions import Version
from processgrid.core.validator.world import World

type _Identity = tuple[str, str, str, str]
"""The kind, package, name and version of a manifest."""


@dataclass(frozen=True, slots=True)
class PinnedManifest:
    """A manifest, read as JSON data, with the name of the package that holds it."""

    package: str
    manifest: JsonObject


@dataclass(frozen=True, slots=True)
class Callee:
    """What a reference of a pinned manifest resolves to: its pin, as commands give it, and it."""

    pin: RunPin
    manifest: Manifest


def _identity(pinned: PinnedManifest) -> _Identity:
    metadata = member(pinned.manifest, "metadata")
    return (
        str(text(pinned.manifest, "kind")),
        pinned.package,
        str(text(metadata, "name")),
        str(text(metadata, "version")),
    )


class UnusableManifestError(ValueError):
    """A pinned manifest has a type or an expression that the interpreter cannot use.

    Static validation rejects the manifest, or the type refers to a schema file.
    """


class _Pinned(Context):
    """The context of static validation for the manifests of a run: references go by the pins."""

    def __init__(
        self, manifests: Iterable[Manifest], schemas: SchemaSet, callees: "_Callees"
    ) -> None:
        super().__init__(World(()), schemas, Accepted(tuple(manifests)))
        self._callees = callees

    def resolve(self, manifest: Manifest, reference: Reference) -> Resolved:
        return Resolved((self._callees.resolve(manifest, reference).manifest,))

    def target(self, manifest: Manifest, pointer: str) -> Manifest | None:
        return self.callee(manifest, pointer).manifest

    def callee(self, manifest: Manifest, pointer: str) -> Callee:
        """Return what the reference at ``pointer`` of ``manifest`` is pinned to."""
        for reference in self.references(manifest):
            if reference.pointer == pointer:
                return self._callees.resolve(manifest, reference)
        raise ValueError(f"no reference is at {pointer} of {manifest.describe()}")


class _Callees:
    """The resolutions of a run, by the package that writes a reference, it and its kind."""

    def __init__(self, manifests: dict[_Identity, Manifest], pins: Sequence[RunResolution]) -> None:
        self.manifests = manifests
        self.pins = {(pin.from_, pin.reference, str(pin.kind)): pin for pin in pins}

    def find(self, manifest: Manifest, reference: Reference) -> RunResolution:
        """Return the resolution of ``reference`` of ``manifest``."""
        for kind in reference.kinds:
            found = self.pins.get((str(manifest.root), reference.text, kind))
            if found is not None:
                return found
        raise ValueError(f"no pin resolves {reference.text} of {manifest.describe()}")

    def resolve(self, manifest: Manifest, reference: Reference) -> Callee:
        """Return the pin and the manifest that ``reference`` of ``manifest`` resolves to."""
        found = self.find(manifest, reference)
        pin = RunPin(
            kind=found.kind,
            package=found.package,
            name=found.name,
            version=found.version,
            digest=found.digest,
        )
        return Callee(pin, self.manifest(found.kind, found))

    def manifest(self, kind: str, pin: RunResolution | RunPin | RunProcessPin) -> Manifest:
        """Return the manifest of ``kind`` that ``pin`` names."""
        found = self.manifests.get((kind, pin.package, pin.name, pin.version))
        if found is None:
            raise ValueError(
                f"no manifest is given for the pinned {kind} {pin.package}/{pin.name} {pin.version}"
            )
        return found


class Program:
    """The process of a run with the manifests it reaches (see the module)."""

    def __init__(self, context: _Pinned, callees: _Callees, process: Manifest) -> None:
        """Compute the scopes of ``process``; ``context`` resolves by ``callees``."""
        self.process = process
        self._context = context
        self._callees = callees
        self._scope = ProcessScope(context, process)
        self.steps = {step.id: step for step in self._scope.process.steps}
        """Every step of the process by its identifier, which is unique in the whole process."""
        spec = member(process.value, "spec")
        self.start = str(text(spec, "start"))
        self.stateful = "state" in spec

    @property
    def context(self) -> Context:
        """The context in which the expressions of the process are checked."""
        return self._context

    def variables(self, step: Step, *, failed: bool = False) -> Variables:
        """Return the variables of the expressions of ``step``.

        With ``failed``, those of the typed failure of its ``onError``.
        """

        def compute() -> Variables:
            found = self._scope.variables(step, failed=failed)
            if found is None:
                raise ValueError(f"the step {step.id} cannot be reached")
            return found

        return self._context.memo((Program.variables, step.id, failed), compute)

    def initial_variables(self) -> Variables:
        """Return the variables of ``initialState``: ``input`` alone."""
        return self._scope.initial()

    def callee(self, step: Step) -> Callee:
        """Return what the ``uses`` of ``step``, a step of the process, is pinned to."""
        return self.resolve(self.process, f"{step.pointer}/uses")

    def resolve(self, manifest: Manifest, pointer: str) -> Callee:
        """Return what the reference at ``pointer`` of ``manifest``, a pinned one, is pinned to."""
        return self._context.callee(manifest, pointer)

    def effects(self, manifest: Manifest) -> frozenset[str]:
        """Return the effects that ``manifest``, a pinned one, has as a skill.

        Those of an agent or a process are the effects of what it calls, by the pins of the run.
        """
        return effects_of(self._context, manifest).effects

    def reached(self, process: RunPin) -> tuple[RunResolution, ...]:
        """Return the pins of a child run of ``process``, in the order of this run's (``I-RUN-3``).

        They are the resolutions that the process reaches, each unchanged.
        """
        found: list[RunResolution] = []

        def add(manifest: Manifest) -> None:
            for reference in self._context.references(manifest):
                resolution = self._callees.find(manifest, reference)
                if resolution not in found:
                    found.append(resolution)

        add(self._callees.manifest(process.kind, process))
        # The list grows while it is gone through, until nothing new is reached.
        for resolution in found:
            add(self._callees.manifest(resolution.kind, resolution))
        return tuple(pin for pin in self._callees.pins.values() if pin in found)

    # --- Types -----------------------------------------------------------------------------------

    def admits_input(self, manifest: Manifest, value: JsonValue) -> bool:
        """Whether ``value`` is valid against the input type of a skill, an agent or a process."""
        return self._admits(manifest, "input", value)

    def admits_output(self, manifest: Manifest, value: JsonValue) -> bool:
        """Whether ``value`` is valid against the output type of a skill, an agent or a process."""
        return self._admits(manifest, "output", value)

    def admits_state(self, value: JsonValue) -> bool:
        """Whether ``value`` is valid against the state type of the process."""
        return self._admits(self.process, "state", value)

    def admits_at(self, pointer: str, value: JsonValue) -> bool:
        """Whether ``value`` is valid against the type at ``pointer`` of the process."""
        return self._validator(
            self.process, pointer, lambda: declared(self._context, self.process, pointer)
        ).admits(value)

    def _admits(self, manifest: Manifest, name: str, value: JsonValue) -> bool:
        return self._validator(
            manifest, f"/spec/{name}", lambda: signature(self._context, manifest, name)
        ).admits(value)

    def _validator(
        self, manifest: Manifest, pointer: str, find: Callable[[], Type | None]
    ) -> Declared:
        def compute() -> Declared:
            found = find()
            if found is None:
                raise UnusableManifestError(
                    f"the type at {pointer} of {manifest.describe()} cannot be used: it is not a"
                    " schema of the type profile, or it refers to a schema file"
                )
            return Declared(found)

        return self._context.memo((Program._validator, manifest.source, pointer), compute)


class Manifests:
    """The manifests the interpreter is given (see the module)."""

    def __init__(self, manifests: Iterable[PinnedManifest], schemas: SchemaSet) -> None:
        """Hold ``manifests``; ``schemas`` are the specification's.

        Two manifests of one kind, package, name and version are refused with ``ValueError``: the
        engine gives the one whose digest is pinned (``I-DECIDE-5``).
        """
        self.schemas = schemas
        self._manifests: dict[_Identity, Manifest] = {}
        for pinned in manifests:
            identity = _identity(pinned)
            if identity in self._manifests:
                raise ValueError(f"two manifests are given for {' '.join(identity)}")
            kind, package, name, version = identity
            self._manifests[identity] = Manifest(
                # The source only tells the manifests apart.
                " ".join(identity),
                pinned.manifest,
                kind,
                name,
                Version.parse(version),
                package,
            )
        self._programs: dict[tuple[RunProcessPin, tuple[RunResolution, ...]], Program] = {}

    def program(self, started: EventRunStarted) -> Program:
        """Return the program of the run that ``started`` began, by its pins."""
        key = (started.process, started.pins)
        if key not in self._programs:
            callees = _Callees(self._manifests, started.pins)
            context = _Pinned(self._manifests.values(), self.schemas, callees)
            process = callees.manifest("Process", started.process)
            self._programs[key] = Program(context, callees, process)
        return self._programs[key]
