"""A package on disk and an executor around it, for the tests of the runtime.

``Package`` writes manifests and code as a person would lay them out. ``Bench`` runs its processes
with memory adapters and a clock that stands still until a test moves it, and checks every history
it returns against the schema of events.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from processgrid import _spec
from processgrid.adapters.memory import (
    ManualClock,
    MemorySecrets,
    MemoryStore,
    MemoryTelemetry,
    MemoryTimers,
)
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Manifests, Unbuilt, decide
from processgrid.core.interpreter.commands import recorded
from processgrid.core.interpreter.events import event_json, read_history
from processgrid.ports import ModelProvider, SkillExecutor, StateStore
from processgrid.runtime.deployment import Deployment, load
from processgrid.runtime.executor import Executor, Run
from processgrid.runtime.jsondata import json_data, write_json
from processgrid.runtime.redaction import Redactor
from processgrid.runtime.redelivery import DEFAULT, Redelivery
from processgrid.runtime.skills import Skills

API = "processgrid/v1alpha1"
TEXT: JsonObject = {"type": "string"}
NUMBER: JsonObject = {"type": "integer"}
EVENT_SCHEMA = "schemas/semantics/event.schema.json"


def record(**properties: JsonValue) -> JsonObject:
    """Return the type of a closed object with these properties, all required."""
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list[JsonValue](properties),
        "additionalProperties": False,
    }


VIAL = record(vial=TEXT)


def manifest(kind: str, name: str, spec: JsonObject, version: str | None = "1.0.0") -> JsonObject:
    metadata: JsonObject = {"name": name}
    if version is not None:
        metadata["version"] = version
    return {"apiVersion": API, "kind": kind, "metadata": metadata, "spec": spec}


def code_skill(
    name: str,
    *,
    input_type: JsonValue = None,
    output_type: JsonValue = None,
    connections: JsonObject | None = None,
    effects: Iterable[str] = (),
) -> JsonObject:
    """Return a skill whose function has its name, in the module ``src/code.py``."""
    spec: JsonObject = {
        "description": "Works.",
        "input": VIAL if input_type is None else input_type,
        "output": TEXT if output_type is None else output_type,
        "effects": list[JsonValue](effects),
        "implementation": {
            "kind": "code",
            "runtime": "python",
            "function": name.replace("-", "_"),
            "source": {"file": "../src/code.py"},
        },
    }
    if connections:
        spec["connections"] = connections
    return manifest("Skill", name, spec)


def process(
    steps: JsonObject,
    *,
    name: str = "check",
    input_type: JsonValue = None,
    output_type: JsonValue = None,
    **members: JsonValue,
) -> JsonObject:
    """Return a process that starts with the first of ``steps``."""
    spec: JsonObject = {
        "input": VIAL if input_type is None else input_type,
        "output": TEXT if output_type is None else output_type,
        "start": next(iter(steps)),
        "steps": steps,
        **members,
    }
    return manifest("Process", name, spec)


def call(uses: str, after: JsonValue = "done", **members: JsonValue) -> JsonObject:
    """Return a skill step that passes the input of the process on."""
    return {"kind": "skill", "uses": f"{uses}@^1", "with": "${ input }", "next": after, **members}


def done(step: str) -> JsonObject:
    """Return the end step that returns the output of ``step``."""
    return {"kind": "end", "output": f"${{ steps.{step}.output }}"}


@dataclass
class Package:
    """A package to be written: its manifests, its one module of code and its other files."""

    manifests: list[JsonObject]
    code: str = ""
    files: Mapping[str, str] = field(default_factory=dict[str, str])
    name: str = "lab"
    spec: JsonObject = field(default_factory=dict[str, JsonValue])

    def write(self, parent: Path) -> Path:
        root = parent / self.name
        descriptor = manifest("Package", self.name, self.spec)
        contents = {"processgrid.yaml": write_json(descriptor), "src/code.py": self.code}
        for each in self.manifests:
            metadata = each["metadata"]
            assert isinstance(metadata, dict)
            contents[f"manifests/{each['kind']}-{metadata['name']}.yaml"] = write_json(each)
        for path, text in {**contents, **self.files}.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
        return root


class Bench:
    """An executor with memory adapters; made inside the event loop of a test."""

    def __init__(
        self,
        *,
        models: ModelProvider | None = None,
        secrets: Mapping[str, str] | None = None,
        executors: Iterable[SkillExecutor] = (),
        groups: Mapping[str, Iterable[str]] | None = None,
        store: StateStore | None = None,
        clock: ManualClock | None = None,
        redeliver_after: timedelta = DEFAULT,
    ) -> None:
        self.store = store or MemoryStore()
        self.clock = clock or ManualClock()
        self.telemetry = MemoryTelemetry()
        self.redactor = Redactor()
        timers = MemoryTimers(self.clock)
        self.skills = Skills(
            models,
            MemorySecrets(secrets or {}),
            tuple(executors),
            self.redactor,
            Redelivery(timers, redeliver_after),
        )
        self.executor = Executor(
            store=self.store,
            timers=timers,
            skills=self.skills,
            redactor=self.redactor,
            telemetry=self.telemetry,
            groups=groups,
        )

    async def start(
        self, deployment: Deployment, value: object = None, *, name: str = "check", run: str = "r1"
    ) -> Run:
        given = json_data({"vial": "V-1"} if value is None else value)
        await self.executor.start(deployment, deployment.processes(name)[-1], run, given)
        return self.executor.run(run)

    async def final(self, run: Run) -> JsonObject:
        """Return the final event of ``run``."""
        return event_json(await within(self.executor.outcome(run)))

    async def history(self, run: str = "r1") -> list[JsonObject]:
        """Return the history of ``run`` as the store has it, every event of it valid."""
        events = list(await self.store.read(run))
        for event in events:
            assert _spec.schema_set().validate(event, EVENT_SCHEMA) == (), event
        assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
        return events

    async def advance(self, **by: float) -> None:
        """Move the clock, and let everything that follows happen."""
        await quiet()
        self.clock.advance(timedelta(**by))
        await quiet()


async def within[T](work: Awaitable[T], seconds: float = 10) -> T:
    """Return the result of ``work``, which must not hang."""
    return await asyncio.wait_for(work, seconds)


async def quiet() -> None:
    """Let the event loop do what it can do without time passing."""
    for _ in range(200):
        await asyncio.sleep(0)


async def until(holds: Callable[[], bool]) -> None:
    """Wait until ``holds``, at most some seconds."""
    async with asyncio.timeout(10):
        while not holds():
            await asyncio.sleep(0.001)


def types(history: Iterable[JsonObject]) -> list[str]:
    """Return the types of the events of ``history``."""
    return [str(event["type"]) for event in history]


def of(history: Iterable[JsonObject], kind: str) -> list[JsonObject]:
    """Return the events of the type ``kind``."""
    return [event for event in history if event["type"] == kind]


class Journal(MemoryStore):
    """A store that keeps what it was asked: every ``append``, and each history as it grew."""

    def __init__(self) -> None:
        super().__init__()
        self.appended: list[tuple[str, list[JsonObject]]] = []
        self.reduced: list[str] = []
        self.results: set[str] = set()
        """The runs whose result is kept beside their history."""

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        self.appended.append((run, deepcopy(list(events))))
        await asyncio.sleep(0)  # A store that takes its time shows what did not wait for it.
        await super().append(run, events)

    async def reduce(
        self, run: str, events: Sequence[JsonObject], result: JsonObject | None = None
    ) -> None:
        self.reduced.append(run)
        await super().reduce(run, events, result)
        if result is not None:
            self.results.add(run)

    async def forget(self, run: str) -> None:
        await super().forget(run)
        self.results.discard(run)

    def grown(self, run: str) -> list[JsonObject]:
        """Return every event that was appended to ``run``, as it was appended."""
        return [event for name, events in self.appended if name == run for event in events]


def follows_the_interpreter(manifests: Manifests, history: list[JsonObject]) -> None:
    """Assert that the events of commands are those that the interpreter emitted, and no others.

    After each external event of a full history come the events of the commands that ``decide``
    returns for the history up to it: each command as it is, in order, with nothing in between
    (``C-APPLY-1`` to ``C-APPLY-3``, ``E-HIST-5``, ``E-HIST-6``, ``E-ORD-2``).
    """
    filled = ("sequence", "time", "fireAt")
    events, at = read_history(history), 0
    while at < len(events):
        assert "cause" not in history[at], history[at]
        commands = decide(manifests, events[: at + 1])
        assert not isinstance(commands, Unbuilt)
        expected = [event_json(recorded(command, 0)) for command in commands]
        actual = history[at + 1 : at + 1 + len(commands)]
        assert [_without(event, filled) for event in actual] == [
            _without(event, filled) for event in expected
        ]
        at += 1 + len(commands)


def _without(event: JsonObject, names: Iterable[str]) -> JsonObject:
    return {name: value for name, value in event.items() if name not in names}


def prepare(package: Package, parent: Path, environment: str | None = None) -> Deployment:
    """Write ``package`` below ``parent`` and load it."""
    return asyncio.run(load(package.write(parent), environment=environment))
