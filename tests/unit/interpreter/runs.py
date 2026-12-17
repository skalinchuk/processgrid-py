"""A run that a test drives by its external events, and the manifests and step kinds it uses.

``Run`` plays the engine: an event from outside is appended to the history, the interpreter decides
on it, and the commands it returns are applied, which appends the events they record. Every event
and command is checked against its schema.
"""

from collections.abc import Callable, Iterable

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import (
    Command,
    Kinds,
    Manifests,
    PinnedManifest,
    StepKind,
    Unbuilt,
    command_json,
    decide,
    read_history,
)
from processgrid.core.interpreter.commands import recorded
from processgrid.core.interpreter.events import (
    UNKNOWN,
    Event,
    EventRunStarted,
    EventSignalReceived,
    RunError,
    event_json,
)
from processgrid.core.interpreter.identifiers import TimerName
from processgrid.core.interpreter.manifests import Program
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.start import initial_state
from processgrid.core.interpreter.state import Activation, Scope, State

SCHEMAS = _spec.schema_set()
API = "processgrid/v1alpha1"
PACKAGE = "lab"
DIGEST = "sha256:" + "0" * 64
RUN = "run-1"
TIME = "2026-03-02T09:15:00Z"
ANY: JsonObject = {}
OPEN: JsonObject = {"type": "object", "additionalProperties": True}


# --- Manifests -----------------------------------------------------------------------------------


def manifest(kind: str, name: str, spec: JsonObject, version: str = "1.0.0") -> JsonObject:
    metadata: JsonObject = {"name": name, "version": version}
    return {"apiVersion": API, "kind": kind, "metadata": metadata, "spec": spec}


def process(
    steps: JsonObject,
    members: JsonObject | None = None,
    *,
    input_type: JsonValue = OPEN,
    output_type: JsonValue = ANY,
) -> JsonObject:
    """Return a process that starts with the first of ``steps``; ``members`` add to its spec."""
    spec: JsonObject = {
        "input": input_type,
        "output": output_type,
        "start": next(iter(steps)),
        "steps": steps,
        **(members or {}),
    }
    return manifest("Process", "analysis", spec)


def skill(
    name: str, version: str = "1.0.0", *, input_type: JsonValue = OPEN, output_type: JsonValue = ANY
) -> JsonObject:
    spec: JsonObject = {"description": "Measures.", "input": input_type, "output": output_type}
    return manifest("Skill", name, {**spec, "effects": []}, version)


def graph(steps: JsonObject) -> JsonObject:
    return {"start": next(iter(steps)), "steps": steps}


def pin(
    name: str,
    reference: str | None = None,
    *,
    kind: str = "Skill",
    version: str = "1.0.0",
    package: str = PACKAGE,
    by: str = PACKAGE,
) -> JsonObject:
    """Return the resolution of ``reference``, written in the package ``by``."""
    return {
        "from": by,
        "reference": reference or f"{name}@^1",
        "kind": kind,
        "package": package,
        "name": name,
        "version": version,
        "digest": DIGEST,
    }


def uses(resolution: JsonObject) -> JsonObject:
    """Return the pin of ``resolution``, as a command gives it."""
    return {name: resolution[name] for name in ("kind", "package", "name", "version", "digest")}


# --- Step kinds ----------------------------------------------------------------------------------


def scripted(
    kind: str,
    enter: Callable[[Reaction, Entry], None],
    *,
    timed_out: Callable[[Reaction, Activation], None] | None = None,
    retried: Callable[[Reaction, Activation], None] | None = None,
    timer_fired: Callable[[Reaction, Activation, TimerName], None] | None = None,
    received: Callable[[Reaction, Activation, Event], None] | None = None,
    signal_received: Callable[[Reaction, EventSignalReceived], None] | None = None,
    state_changed: Callable[[Reaction], None] | None = None,
    scope_completed: Callable[[Reaction, Activation, Scope], None] | None = None,
    scope_failed: Callable[[Reaction, Activation, Scope, RunError], None] | None = None,
) -> StepKind:
    """Return a step kind that takes the name ``kind`` and has the rules given, for one test."""
    entering = enter

    class Scripted(StepKind):
        name = kind

        def enter(self, reaction: Reaction, entry: Entry) -> None:
            entering(reaction, entry)

        def timed_out(self, reaction: Reaction, activation: Activation) -> None:
            (timed_out or super().timed_out)(reaction, activation)

        def retried(self, reaction: Reaction, activation: Activation) -> None:
            (retried or super().retried)(reaction, activation)

        def timer_fired(self, reaction: Reaction, activation: Activation, timer: TimerName) -> None:
            (timer_fired or super().timer_fired)(reaction, activation, timer)

        def received(self, reaction: Reaction, activation: Activation, event: Event) -> None:
            (received or super().received)(reaction, activation, event)

        def signal_received(self, reaction: Reaction, event: EventSignalReceived) -> None:
            (signal_received or super().signal_received)(reaction, event)

        def state_changed(self, reaction: Reaction) -> None:
            (state_changed or super().state_changed)(reaction)

        def scope_completed(self, reaction: Reaction, activation: Activation, scope: Scope) -> None:
            (scope_completed or super().scope_completed)(reaction, activation, scope)

        def scope_failed(
            self, reaction: Reaction, activation: Activation, scope: Scope, error: RunError
        ) -> None:
            (scope_failed or super().scope_failed)(reaction, activation, scope, error)

    return Scripted()


# --- Runs ----------------------------------------------------------------------------------------


def command(kind: str, /, **members: JsonValue) -> JsonObject:
    """Return a command as ``Run`` gives it: without its cause."""
    return {"type": kind, **members}


def check(value: JsonObject, what: str) -> JsonObject:
    """Return ``value`` when it is valid against the schema of an ``event`` or a ``command``."""
    found = SCHEMAS.validate(value, f"schemas/semantics/{what}.schema.json")
    assert [(d.pointer, d.message) for d in found] == [], value
    return value


def started(
    pins: Iterable[JsonObject] = (), data: JsonValue = None, *, package: str = PACKAGE
) -> JsonObject:
    """Return ``run.started`` of the process ``analysis`` 1.0.0 with the input ``data``."""
    return check(
        {
            "type": "run.started",
            "sequence": 1,
            "time": TIME,
            "runId": RUN,
            "process": {
                "package": package,
                "name": "analysis",
                "version": "1.0.0",
                "digest": DIGEST,
            },
            "input": {} if data is None else data,
            "pins": list(pins),
            "environment": "staging",
            "trigger": {"name": "sample-registered", "type": "event", "context": {}},
        },
        "event",
    )


class Run:
    """A run of a process of the package ``lab`` (see the module)."""

    def __init__(
        self,
        analysis: JsonObject,
        *others: JsonObject,
        pins: Iterable[JsonObject] = (),
        data: JsonValue = None,
        kinds: Kinds | None = None,
    ) -> None:
        self.manifests = Manifests(
            [PinnedManifest(PACKAGE, value) for value in (analysis, *others)], SCHEMAS
        )
        self.kinds = kinds
        self.history = [started(pins, data)]

    @property
    def program(self) -> Program:
        first = read_history(self.history)[0]
        assert isinstance(first, EventRunStarted)
        return self.manifests.program(first)

    def state(self, *, reacted: int | None = None) -> State:
        """Return the state folded from the history.

        Its events up to the sequence ``reacted`` are reacted to, by default all of them.
        """
        first, *rest = read_history(self.history)
        assert isinstance(first, EventRunStarted)
        initial = initial_state(self.program, first)
        assert not isinstance(initial, RunError)
        state = State(first, self.program.steps, initial)
        for event in rest:
            state.apply(event)
        state.react_to(len(self.history) if reacted is None else reacted)
        return state

    def record(self, kind: str, /, **members: JsonValue) -> None:
        """Append an event to the history, and decide nothing."""
        event: JsonObject = {"type": kind, "sequence": len(self.history) + 1, "time": TIME}
        self.history.append(check({**event, **members}, "event"))

    def decide(self) -> tuple[Command, ...] | Unbuilt:
        return decide(self.manifests, read_history(self.history), self.kinds)

    def react(self) -> list[JsonObject]:
        """Decide on the history, apply the commands and return them, without their causes."""
        found = self.decide()
        assert not isinstance(found, Unbuilt), found
        self.apply(found)
        commands = [check(command_json(each), "command") for each in found]
        return [{name: each[name] for name in each if name != "cause"} for each in commands]

    def apply(self, commands: Iterable[Command]) -> None:
        """Append the events that ``commands`` record."""
        for each in commands:
            event = event_json(recorded(each, len(self.history) + 1))
            filled = {name: TIME if item == UNKNOWN else item for name, item in event.items()}
            self.history.append(check(filled, "event"))

    def start(self) -> list[JsonObject]:
        """Return the reaction to ``run.started``."""
        return self.react()

    def send(self, kind: str, /, **members: JsonValue) -> list[JsonObject]:
        """Return the reaction to an event from outside."""
        self.record(kind, **members)
        return self.react()


def reaction(run: Run, *, kinds: Kinds | None = None) -> Reaction:
    """Return the reaction to the last event of ``run`` before any rule was applied."""
    last = read_history(run.history)[-1]
    return Reaction(run.program, kinds or Kinds([]), run.state(), last)
