"""The executor of embedded runs: it calls the interpreter and does what its commands ask.

Every run is a history that is written in one way only. An external event - a result, a timer that
fired, something a person did - is appended; the interpreter is called on the whole history; the
events of the commands it returns are appended in one change; and only then is done what the
commands ask of the world (``C-APPLY``, ``E-ORD-2``). One lock for each run keeps this whole.

What a command asks of the world is read from the event it recorded and from the history, never
from memory. So ``resume`` does again, after a restart, exactly what was outstanding.

Work outside - a skill, a call of a model - is a task of the event loop for each delivery. Its
result is one more external event, recorded only while the history still waits for it
(``processgrid.runtime.ledger``). A task that is given up is cancelled; a result that arrives all
the same is recorded, and the interpreter ignores it.

An exception of user code or of an adapter that delivers is a typed failure of the run. An
exception of the engine itself, or of its store, stops the run where it is: ``outcome`` then raises
``EngineError`` rather than wait for ever.
"""

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.interpreter import (
    Command,
    Manifests,
    Unbuilt,
    decide,
    read_history,
)
from processgrid.core.interpreter.commands import recorded
from processgrid.core.interpreter.events import (
    Event,
    EventAgentApprovalRequested,
    EventAgentGuardrailRequested,
    EventAgentModelCallRequested,
    EventAgentToolCallRequested,
    EventRunCancelled,
    EventRunCancelRequested,
    EventRunCompleted,
    EventRunFailed,
    EventRunStarted,
    EventStepCancelled,
    EventStepCompleted,
    EventStepFailed,
    EventStepRetryScheduled,
    EventStepScheduled,
    EventSubprocessCancelRequested,
    EventSubprocessStarted,
    EventTimerCancelled,
    EventTimerStarted,
    RunError,
    RunPin,
    event_json,
    given,
    model_json,
    read_event,
)
from processgrid.core.interpreter.identifiers import parse_activation
from processgrid.core.interpreter.manifests import Callee
from processgrid.core.interpreter.start import initial_state
from processgrid.core.interpreter.state import State
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import declared
from processgrid.core.validator.values import member, spec_of
from processgrid.ports import (
    ModelResponse,
    StateStore,
    Telemetry,
    Timers,
    TypedError,
)
from processgrid.runtime import instants
from processgrid.runtime.called import agent_process
from processgrid.runtime.capture import Capture, reduce
from processgrid.runtime.conversation import agent_request
from processgrid.runtime.deployment import Bindings, Deployment
from processgrid.runtime.failures import describe, error_json
from processgrid.runtime.ledger import Key, Ledger, call_key, step_key, timer_key
from processgrid.runtime.people import Approval, People, Task, TaskError, approval_id
from processgrid.runtime.redaction import Redactor
from processgrid.runtime.skills import Invocation, Place, Skills, pinned_manifest

_LOG = logging.getLogger("processgrid")
_EVENT = "schemas/semantics/event.schema.json"


class EngineError(Exception):
    """The engine cannot go on with a run; the run has not ended, and never will."""


class UnknownRunError(LookupError):
    """The engine has no run of this identifier."""


@dataclass(eq=False)
class Run:
    """A run that the executor holds."""

    id: str
    place: Place
    manifests: Manifests
    events: list[Event] = field(default_factory=list[Event])
    """The live history, with every payload in full (``E-RED-4``); empty once the run ended."""
    ledger: Ledger = field(default_factory=Ledger)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    deliveries: dict[Key, asyncio.Task[object]] = field(
        default_factory=dict[Key, "asyncio.Task[object]"]
    )
    work: set[asyncio.Task[object]] = field(default_factory=set["asyncio.Task[object]"])
    """Every task that is doing something for the run."""
    started: "list[Run]" = field(default_factory=list["Run"])
    """The runs that it started: child runs, and agents and processes called as skills."""
    done: asyncio.Event = field(default_factory=asyncio.Event)
    final: Event | None = None
    """The event that ended the run."""
    broken: BaseException | None = None
    """Why the engine cannot go on with the run."""

    @property
    def capture(self) -> Capture:
        """The payload capture of the environment of the run."""
        return self.place.deployment.capture

    @property
    def tree(self) -> "Iterable[Run]":
        """The run and every run it started, directly or not."""
        yield self
        for each in self.started:
            yield from each.tree


class Executor:
    """Executes runs with the adapters it is given (see the module)."""

    def __init__(  # noqa: PLR0913 - one parameter for each adapter
        self,
        *,
        store: StateStore,
        timers: Timers,
        skills: Skills,
        redactor: Redactor,
        telemetry: Telemetry | None = None,
        groups: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        """Hold no run; ``groups`` says which groups each user is in."""
        self._store = store
        self._timers = timers
        self._skills = skills
        self._redactor = redactor
        self._telemetry = telemetry
        self._groups = groups or {}
        self._runs: dict[str, Run] = {}
        self._unwanted: set[str] = set()
        """The child runs that their parents asked to be cancelled."""
        self._changed = asyncio.Event()

    # --- Runs ------------------------------------------------------------------------------------

    def run(self, identifier: str) -> Run:
        """Return the run ``identifier``; ``UnknownRunError`` when there is none."""
        found = self._runs.get(identifier)
        if found is None:
            raise UnknownRunError(f"the engine has no run '{identifier}'")
        return found

    async def start(
        self, deployment: Deployment, process: Manifest, run: str, given: JsonValue
    ) -> None:
        """Create the run ``run`` of ``process`` with the input ``given``, which is valid."""
        members: JsonObject = {
            "runId": run,
            "process": model_json(deployment.process_pin(process)),
            "input": self._redactor.value(given),
            "pins": list[JsonValue](deployment.resolutions(process)),
            "environment": deployment.environment.name,
        }
        await self._create(deployment, deployment.manifests, deployment.bindings, members)

    async def _create(
        self,
        deployment: Deployment,
        manifests: Manifests,
        bindings: Bindings,
        members: JsonObject,
    ) -> Run:
        """Record ``run.started`` with ``members`` in a new history, and react to it."""
        identifier = str(members["runId"])
        if identifier in self._runs:
            raise EngineError(f"the engine has a run '{identifier}' already")
        event = self._external({"type": "run.started", **members}, [])
        run = self._hold(deployment, manifests, bindings, event)
        try:
            await self._uncancelled(run, self._begin(run, event))
        except Exception:
            # The store refused the first event: there is no such run.
            del self._runs[identifier]
            raise
        return run

    def _hold(
        self, deployment: Deployment, manifests: Manifests, bindings: Bindings, started: Event
    ) -> Run:
        # A history begins with run.started.
        assert isinstance(started, EventRunStarted)  # noqa: S101 - see above
        place = Place(manifests.program(started), deployment, bindings)
        run = self._runs[started.run_id] = Run(started.run_id, place, manifests)
        return run

    async def _begin(self, run: Run, event: Event) -> Exception | None:
        async with run.lock:
            try:
                await self._append(run, [event])
            except Exception as problem:
                return problem
            await self._guarded(run, self._react(run))
        return None

    async def resume(self, deployment: Deployment, identifier: str) -> None:
        """Take up the run ``identifier`` from its history in the store (``C-APPLY-8``)."""
        history = read_history(await self._store.read(identifier))
        if not history:
            raise UnknownRunError(f"the store has no run '{identifier}'")
        await self._resume(deployment, deployment.manifests, deployment.bindings, history)

    async def _resume(
        self,
        deployment: Deployment,
        manifests: Manifests,
        bindings: Bindings,
        history: tuple[Event, ...],
    ) -> Run:
        run = self._hold(deployment, manifests, bindings, history[0])
        run.events = list(history)
        for event in history:
            run.ledger.record(event)
        if run.ledger.ended:
            run.final, run.events = history[-1], []
            run.done.set()
        else:
            self._spawn(run, self._take_up(run))
        return run

    async def _take_up(self, run: Run) -> None:
        async with run.lock:
            outstanding = _outstanding(run)
            for event in outstanding:
                await self._perform(run, event)
            # The engine may have stopped before it reacted to the last event (E-ORD-2).
            await self._react(run)

    async def outcome(self, run: Run) -> Event:
        """Wait for the end of ``run`` and return its final event, with its payload in full."""
        await run.done.wait()
        if run.broken is not None:
            reason = self._redactor.text(f"{type(run.broken).__name__}: {run.broken}")
            raise EngineError(f"the engine cannot go on with the run {run.id}: {reason}")
        # A run is done when it is broken or has ended.
        assert run.final is not None  # noqa: S101 - see above
        return run.final

    async def history(self, run: Run) -> list[JsonObject]:
        """Return a copy of the history of ``run``, reduced as its environment says."""
        async with run.lock:
            events = await self._store.read(run.id)
            if run.final is not None:
                # It was reduced when the run ended.
                return list(events)
            return [reduce(event, run.capture) for event in events]

    async def close(self) -> None:
        """Stop everything that still executes; the runs stay where they are."""
        for run in list(self._runs.values()):
            await self._stop(run)
            tasks = [task for task in run.work if task is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            if tasks:
                # Code that does not heed its cancellation is left behind.
                await asyncio.wait(tasks, timeout=1)
            if run.final is None and run.broken is None:
                run.broken = EngineError("the engine was closed")
                run.done.set()
        self._notify()

    # --- Recording -------------------------------------------------------------------------------

    def _time(self, events: list[Event]) -> str:
        """Return the time of the next event: the clock's, never earlier than the last event."""
        now = self._timers.now()
        if events:
            now = max(now, instants.read(events[-1].time))
        return instants.write(now)

    def _external(self, members: JsonObject, events: list[Event]) -> Event:
        """Return the event ``members`` as the next of ``events``."""
        return read_event({**members, "sequence": len(events) + 1, "time": self._time(events)})

    def _check(self, members: JsonObject) -> None:
        """Refuse, with ``ValueError``, an event from a caller that its schema does not admit."""
        complete: JsonObject = {**members, "sequence": 2, "time": "2000-01-01T00:00:00Z"}
        problems = _spec.schema_set().validate(complete, _EVENT)
        if problems:
            raise ValueError("; ".join(f"{p.pointer or 'event'}: {p.message}" for p in problems))

    async def record(
        self, run: Run, members: JsonObject, check: Callable[[], None] | None = None
    ) -> bool:
        """Record the external event ``members`` and apply what follows; whether it was recorded.

        It is not when the history does not wait for it (``E-HIST-7``), or has ended. ``check`` may
        refuse it by raising a ``TaskError``: it is called when the event would be the next one.
        """
        result = await self._uncancelled(run, self._record(run, members, check))
        return result is True

    async def _record(
        self, run: Run, members: JsonObject, check: Callable[[], None] | None
    ) -> bool | TaskError:
        async with run.lock:
            if run.broken is not None:
                return False
            event = self._external(members, run.events)
            if not run.ledger.admits(event):
                return False
            if check is not None:
                try:
                    check()
                except TaskError as refusal:
                    return refusal
            await self._append(run, [event])
            await self._react(run)
            return True

    async def _uncancelled[T](self, run: Run, work: Coroutine[object, object, T]) -> T:
        """Do ``work`` to its end even if the caller is cancelled, and raise what it returns.

        A change of a history is never left half done.
        """
        result = await asyncio.shield(self._spawn(run, work))
        if isinstance(result, Exception):
            raise result
        return result  # type: ignore[return-value]  # what the work returned, as nothing was raised

    async def _append(self, run: Run, events: list[Event]) -> None:
        """Append ``events`` to the history of ``run`` in one change (``C-APPLY-1``)."""
        written = [event_json(event) for event in events]
        await self._store.append(run.id, written)
        for event, data in zip(events, written, strict=True):
            run.events.append(event)
            run.ledger.record(event)
            await self._tell(run, data)

    async def _tell(self, run: Run, event: JsonObject) -> None:
        if self._telemetry is not None:
            try:
                await self._telemetry.event(run.id, reduce(event, run.capture))
            except Exception as problem:
                _LOG.warning("telemetry of %s failed: %s", run.id, type(problem).__name__)

    async def _react(self, run: Run) -> None:
        """Call the interpreter, record its commands, and then do what they ask."""
        commands = decide(run.manifests, run.events)
        if isinstance(commands, Unbuilt):
            raise EngineError(commands.describe())
        if commands:
            events = self._recorded(run, commands)
            await self._append(run, events)
            for event in events:
                await self._perform(run, event)
        self._notify()

    def _recorded(self, run: Run, commands: tuple[Command, ...]) -> list[Event]:
        """Return the events that record ``commands``: their members, and nothing else but these."""
        now = self._time(run.events)
        events: list[Event] = []
        for sequence, command in enumerate(commands, start=len(run.events) + 1):
            event = recorded(command, sequence)
            filled = {"time": now}
            due = _due(event, instants.read(now))
            if due is not None:
                filled["fire_at"] = due
            events.append(event.model_copy(update=filled))
        return events

    # --- Doing what a command asks ---------------------------------------------------------------

    async def _perform(self, run: Run, event: Event) -> None:
        """Do what the command that recorded ``event`` asks of the world."""
        match event:
            case EventStepScheduled() if event.invocation is not None:
                key = step_key(event.activation, event.attempt)
                self._deliver(run, key, self._step(run, event, event.invocation.idempotency_key))
            case EventAgentModelCallRequested():
                self._deliver(run, call_key(event), self._model_call(run, event))
            case EventAgentToolCallRequested():
                self._deliver(run, call_key(event), self._tool_call(run, event))
            case EventAgentGuardrailRequested():
                self._deliver(run, call_key(event), self._guardrail(run, event))
            case EventTimerStarted() | EventStepRetryScheduled():
                await self._start_timer(run, event.timer, instants.read(event.fire_at))
            case EventTimerCancelled():
                await self._timers.cancel(run.id, event.timer)
            case EventStepFailed() | EventStepCancelled() | EventStepCompleted():
                self._give_up(run, event.activation)
            case EventSubprocessStarted():
                # Read now: a run that does not wait for its child may end before it is created.
                self._spawn(run, self._start_child(run, event, _start_of_child(run, event)))
            case EventSubprocessCancelRequested():
                self._spawn(run, self._cancel_child(run, event.run_id))
            case EventRunCompleted() | EventRunFailed() | EventRunCancelled():
                await self._finish(run, event)
            case _:
                return

    async def _start_timer(self, run: Run, timer: str, due: datetime) -> None:
        async def fire() -> None:
            if self._timers.now() < due:
                # A timer never fires early, whatever the port does (C-APPLY-5).
                await self._start_timer(run, timer, due)
            else:
                await self.record(run, {"type": "timer.fired", "timer": timer})

        await self._timers.start(run.id, timer, due, fire)

    def _give_up(self, run: Run, activation: str) -> None:
        """Stop what still executes for ``activation``, as far as it heeds it (``C-APPLY-6``)."""
        for key, task in list(run.deliveries.items()):
            if key[1] == activation:
                task.cancel()
                del run.deliveries[key]

    async def _stop(self, run: Run) -> None:
        for key, _ in run.ledger.awaited:
            if key[0] == "timer":
                await self._timers.cancel(run.id, key[1])
        for task in run.deliveries.values():
            task.cancel()
        run.deliveries.clear()

    async def _finish(self, run: Run, event: Event) -> None:
        """Reduce the history of a run that ended, and tell whoever waits for it."""
        await self._stop(run)
        if run.capture != Capture():
            kept = [reduce(event_json(each), run.capture) for each in run.events]
            await self._store.reduce(run.id, kept)
        started = run.events[0]
        run.final, run.events = event, []
        run.done.set()
        parent = started.parent if isinstance(started, EventRunStarted) else None
        if parent is not None and parent.mode == "sync":
            holder = self._runs.get(parent.run_id)
            if holder is not None:
                self._spawn(
                    holder, self._child_ended(holder, run, parent.activation, parent.attempt)
                )

    # --- Work outside ----------------------------------------------------------------------------

    def _deliver(self, run: Run, key: Key, work: Awaitable[JsonObject]) -> None:
        """Do ``work`` and record the event it returns, unless it is given up before."""

        async def deliver() -> None:
            members = await work
            # From here on nothing cancels this task: recording its result may end what it was for.
            if run.deliveries.get(key) is task:
                del run.deliveries[key]
            await self.record(run, members)

        task = self._spawn(run, deliver())
        run.deliveries[key] = task

    async def _outcome_of(
        self, run: Run, pin: RunPin, invocation: Invocation, output: str = "output"
    ) -> JsonObject:
        """Run the skill of ``pin``, and return its output or its error as members of an event."""
        place = run.place
        callee = Callee(pin, pinned_manifest(place.program, pin))

        async def nested(place: Place, pin: RunPin, work: Invocation) -> JsonValue:
            return await self._nested(run, place, pin, work)

        try:
            found = await self._skills.invoke(place, callee, invocation, nested)
            clean = self._redactor.value(found)
            # What is recorded is of the output type, also when a secret was replaced in it.
            if clean != found and not place.program.admits_output(callee.manifest, clean):
                raise TypedError(
                    "output-invalid",
                    f"The output of '{pin.name}' is not of its output type without the secret in"
                    " it.",
                )
        except TypedError as failure:
            return {"error": error_json(failure, self._redactor)}
        return {output: clean}

    async def _step(self, run: Run, event: EventStepScheduled, key: str) -> JsonObject:
        about: JsonObject = {"activation": event.activation, "attempt": event.attempt}
        await self.record(run, {"type": "step.started", **about})
        # A step that is delivered has a skill.
        assert event.uses is not None  # noqa: S101 - see above
        result = await self._outcome_of(
            run, event.uses, Invocation(event.input, key, event.attempt)
        )
        kind = "step.failed" if "error" in result else "step.completed"
        return {"type": kind, **about, **result}

    async def _tool_call(self, run: Run, event: EventAgentToolCallRequested) -> JsonObject:
        work = Invocation(event.arguments, event.idempotency_key)
        result = await self._outcome_of(run, event.skill, work)
        kind = "agent.tool-call-failed" if "error" in result else "agent.tool-call-completed"
        about: JsonObject = {
            "activation": event.activation,
            "turn": event.turn,
            "index": event.index,
        }
        return {"type": kind, **about, **result}

    async def _guardrail(self, run: Run, event: EventAgentGuardrailRequested) -> JsonObject:
        work = Invocation(event.value, event.idempotency_key)
        result = await self._outcome_of(run, event.skill, work, "verdict")
        # What is of the output type of a guardrail is a verdict: static validation saw to it.
        kind = "agent.guardrail-failed" if "error" in result else "agent.guardrail-completed"
        about: JsonObject = {
            "activation": event.activation,
            "guardrail": model_json(event.guardrail),
        }
        return {"type": kind, **about, **result}

    async def _model_call(self, run: Run, event: EventAgentModelCallRequested) -> JsonObject:
        about: JsonObject = {
            "activation": event.activation,
            "turn": event.turn,
            "attempt": event.attempt,
        }
        try:
            response = await self._ask(run, event)
            members: JsonObject = {"type": "agent.model-call-completed", **about, **response}
            try:
                self._check(members)
            except ValueError as problem:
                raise TypedError(
                    "execution-failed", f"The model answered badly: {problem}"
                ) from None
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            failure = TypedError("execution-failed", "The model provider cancelled itself.")
        except BaseException as raised:
            failure = describe(raised)
        else:
            return members
        error = error_json(failure, self._redactor)
        return {"type": "agent.model-call-failed", **about, "error": error}

    async def _ask(self, run: Run, event: EventAgentModelCallRequested) -> JsonObject:
        """Call the model with the conversation up to the turn, and return what it answered."""
        place = run.place
        step = place.program.steps[parse_activation(event.activation).step]
        callee = place.program.callee(step)
        pin, agent = callee.pin, callee.manifest
        model = member(spec_of(agent), "model")
        instructions = place.deployment.content(pin).text(spec_of(agent)["instructions"])
        connection = self._skills.model_connection(place, str(model["connection"]))
        request = agent_request(place.program, run.events, event, agent, instructions, connection)
        response = await self._skills.ask(request)
        return self._answer_of(response, agent)

    def _answer_of(self, response: ModelResponse, agent: Manifest) -> JsonObject:
        usage: JsonObject = {
            "inputTokens": response.usage.input_tokens,
            "outputTokens": response.usage.output_tokens,
        }
        budget = member(member(member(spec_of(agent), "policy"), "budget"), "cost")
        if budget:
            cost = response.usage.cost
            if cost is None or cost.get("currency") != budget["currency"]:
                raise TypedError(
                    "execution-failed",
                    f"The model provider reports no cost in {budget['currency']}, the currency of"
                    " the budget.",
                )
            usage["cost"] = cost
        if response.output is not ABSENT:
            return {"output": self._redactor.value(response.output), "usage": usage}
        calls: list[JsonValue] = [
            {
                "name": self._redactor.text(call.name),
                "arguments": self._redactor.value(call.arguments),
            }
            for call in response.tool_calls
        ]
        return {"toolCalls": calls, "usage": usage}

    # --- Runs that a run starts ------------------------------------------------------------------

    async def _start_child(
        self, run: Run, event: EventSubprocessStarted, members: JsonObject
    ) -> None:
        """Create the child run, or take it up when the store has it (``C-APPLY-9``).

        ``members`` are those of its ``run.started``.
        """
        deployment = run.place.deployment
        try:
            history = read_history(await self._store.read(event.run_id))
            if history:
                child = await self._resume(deployment, run.manifests, run.place.bindings, history)
                if child.final is not None and event.mode == "sync":
                    await self._child_ended(run, child, event.activation, event.attempt)
            else:
                child = await self._create(deployment, run.manifests, run.place.bindings, members)
        except Exception as problem:
            _LOG.warning("the run %s was not created: %s", event.run_id, type(problem).__name__)
            if event.mode == "sync":
                error = error_json(
                    TypedError("unavailable", "The child run could not be created."),
                    self._redactor,
                )
                await self.record(
                    run,
                    _child_members(event.activation, event.attempt, event.run_id, {"error": error}),
                )
            return
        run.started.append(child)
        if child.id in self._unwanted:
            await self._cancel_child(run, child.id)
        self._notify()

    async def _child_ended(self, run: Run, child: Run, activation: str, attempt: int) -> None:
        """Record the end of ``child`` in ``run`` (``C-APPLY-10``)."""
        match child.final:
            case EventRunCompleted(output=output):
                result: JsonObject = {"output": output}
            case EventRunFailed(error=error):
                result = {"error": model_json(error)}
            case _:
                reason = getattr(child.final, "reason", None)
                cancelled: JsonObject = {"type": "cancelled"}
                if reason is not None:
                    cancelled["message"] = str(reason)
                result = {"error": cancelled}
        await self.record(run, _child_members(activation, attempt, child.id, result))

    async def _cancel_child(self, run: Run, child: str) -> None:
        """Ask the child run to be cancelled, once, unless it has ended (``C-APPLY-11``)."""
        self._unwanted.add(child)
        found = self._runs.get(child)
        # One that is still being created is cancelled as soon as it is there.
        if found is not None and not any(
            isinstance(event, EventRunCancelRequested) for event in found.events
        ):
            await self.record(found, {"type": "run.cancel-requested"})

    async def _nested(
        self, run: Run, place: Place, pin: RunPin, invocation: Invocation
    ) -> JsonValue:
        """Run the agent or the process of ``pin`` in a run of its own, and return its output.

        The identifier of the run is made of the idempotency key and the attempt, so a delivery
        that is repeated finds the run of the first one.
        """
        name = f"{invocation.key} {invocation.attempt}"
        identifier = f"call-{hashlib.sha256(name.encode()).hexdigest()[:32]}"
        child = self._runs.get(identifier)
        if child is None:
            manifests, process = run.manifests, pin
            pins: list[JsonValue] = [model_json(each) for each in place.program.reached(pin)]
            if pin.kind == "Agent":
                manifests, process, pins = agent_process(place.deployment, pin, pins)
            members: JsonObject = {
                "runId": identifier,
                "process": _without_kind(process),
                "input": invocation.input,
                "pins": pins,
                "environment": place.deployment.environment.name,
            }
            history = read_history(await self._store.read(identifier))
            deployment, bindings = place.deployment, place.bindings
            child = (
                await self._resume(deployment, manifests, bindings, history)
                if history
                else await self._create(deployment, manifests, bindings, members)
            )
            run.started.append(child)
            self._notify()
        try:
            final = await self.outcome(child)
        except asyncio.CancelledError:
            self._spawn(child, self._cancel_child(run, child.id))
            raise
        match final:
            case EventRunCompleted():
                return final.output
            case EventRunFailed():
                error = final.error
                raise TypedError(error.type, error.message, given(error, "payload"))
            case _:
                raise TypedError("cancelled", f"The run of '{pin.name}' was cancelled.")

    # --- People and signals ----------------------------------------------------------------------

    def _people(self, run: Run) -> People:
        return People(run.place.deployment.principals, self._groups)

    async def signal(
        self, run: Run, name: str, payload: JsonValue | Absent, by: str | None
    ) -> bool:
        """Record that a signal was sent; ``False`` when the run has ended."""
        members: JsonObject = {"type": "signal.received", "name": name}
        if payload is not ABSENT:
            members["payload"] = self._redactor.value(payload)
        if by is not None:
            members["by"] = by
        self._check(members)
        return await self.record(run, members)

    async def cancel(self, run: Run, reason: str | None, by: str | None) -> bool:
        """Record that the run is to be cancelled; ``False`` when it has ended."""
        members: JsonObject = {"type": "run.cancel-requested"}
        if reason is not None:
            members["reason"] = self._redactor.text(reason)
        if by is not None:
            members["by"] = by
        self._check(members)
        return await self.record(run, members)

    def tasks(self, run: Run) -> list[Task]:
        """Return the open tasks of ``run`` and of the runs it started."""
        found: list[Task] = []
        for each in run.tree:
            if each.done.is_set():
                continue
            for activation, task in each.ledger.tasks.items():
                found.append(
                    Task(
                        run=each.id,
                        id=activation,
                        step=parse_activation(activation).step,
                        title=task.created.title,
                        instructions=task.created.instructions,
                        form=_form(each, activation),
                        assignees=task.assignees,
                        claimant=task.claimant,
                    )
                )
        return found

    def approvals(self, run: Run) -> list[Approval]:
        """Return the calls that wait for an approval, in ``run`` and the runs it started."""
        return [
            Approval(
                each.id, approval_id(event), event.skill.name, tuple(event.effects), event.arguments
            )
            for each in run.tree
            if not each.done.is_set()
            for _, event in each.ledger.awaited
            if isinstance(event, EventAgentApprovalRequested)
        ]

    async def _act(
        self, run: Run, task: str, members: JsonObject, check: Callable[[], None]
    ) -> None:
        self._check(members)
        if not await self.record(run, members, check):
            raise TaskError(f"the run {run.id} has no open task '{task}'")

    async def claim(self, run: Run, task: str, by: str) -> None:
        """Record that ``by`` claims the task."""
        members: JsonObject = {"type": "human-task.claimed", "activation": task, "by": by}
        people = self._people(run)
        await self._act(run, task, members, lambda: people.check_claim(by, run.ledger.tasks[task]))

    async def delegate(self, run: Run, task: str, by: str, to: str) -> None:
        """Record that ``by`` hands the task to ``to``."""
        members: JsonObject = {
            "type": "human-task.delegated",
            "activation": task,
            "by": by,
            "to": to,
        }
        people = self._people(run)
        await self._act(
            run, task, members, lambda: people.check_delegate(by, to, run.ledger.tasks[task])
        )

    async def answer(self, run: Run, task: str, answer: JsonValue, by: str) -> None:
        """Record the answer of ``by``, which must be valid against the form of the task."""
        clean = self._redactor.value(answer)
        members: JsonObject = {
            "type": "human-task.answered",
            "activation": task,
            "by": by,
            "answer": clean,
        }
        people = self._people(run)

        def check() -> None:
            people.check_answer(by, run.ledger.tasks[task])
            step = run.place.program.steps[parse_activation(task).step]
            if not run.place.program.admits_at(f"{step.pointer}/form", clean):
                raise TaskError(f"the answer is not valid against the form of the task '{task}'")

        await self._act(run, task, members, check)

    async def decide_approval(
        self, run: Run, approval: str, *, granted: bool, by: str, reason: str | None
    ) -> None:
        """Record that ``by`` approves or refuses a call."""
        event = next(
            (
                event
                for _, event in run.ledger.awaited
                if isinstance(event, EventAgentApprovalRequested) and approval_id(event) == approval
            ),
            None,
        )
        if event is None or run.done.is_set():
            raise TaskError(f"the run {run.id} has no open approval '{approval}'")
        asked = model_json(event)
        about: JsonObject = {
            name: asked[name] for name in ("turn", "index", "guardrail") if name in asked
        }
        kind = "agent.approval-granted" if granted else "agent.approval-denied"
        members: JsonObject = {"type": kind, "activation": event.activation, **about, "by": by}
        if reason is not None and not granted:
            members["reason"] = self._redactor.text(reason)
        people = self._people(run)
        await self._act(run, approval, members, lambda: people.check_exists(by))

    # --- Tasks of the event loop -----------------------------------------------------------------

    def _spawn[T](self, run: Run, work: Coroutine[object, object, T]) -> "asyncio.Task[T | None]":
        """Do ``work`` in a task of its own, which never ends with an exception."""
        task = asyncio.create_task(self._guarded(run, work))
        run.work.add(task)

        def ended(_: object) -> None:
            run.work.discard(task)
            self._notify()

        task.add_done_callback(ended)
        return task

    async def _guarded[T](self, run: Run, work: Awaitable[T]) -> T | None:
        try:
            return await work
        except asyncio.CancelledError:
            raise
        except Exception as problem:
            await self._break(run, problem)
            return None

    async def _break(self, run: Run, problem: BaseException) -> None:
        """Stop a run that the engine cannot go on with, and those that wait for it."""
        if run.broken is not None or run.final is not None:
            return
        run.broken = problem
        _LOG.error("the run %s cannot go on: %s", run.id, type(problem).__name__)
        started = run.events[0] if run.events else None
        for task in run.deliveries.values():
            task.cancel()
        run.deliveries.clear()
        run.done.set()
        parent = started.parent if isinstance(started, EventRunStarted) else None
        holder = None if parent is None else self._runs.get(parent.run_id)
        if holder is not None and parent is not None and parent.mode == "sync":
            await self._break(holder, problem)
        self._notify()

    def _notify(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    async def settled(self, run: Run) -> None:
        """Wait until ``run`` has ended, or goes no further unless somebody acts on it.

        It goes no further when nothing executes in it, or in a run it started, and either a task or
        an approval is open or no timer is running.
        """
        while not run.done.is_set():
            # Taken first, so that no change is missed while the state is looked at.
            changed = self._changed
            live = [each for each in run.tree if not each.done.is_set()]
            busy = any(each.lock.locked() or _executes(each) for each in live)
            timed = any(key[0] == "timer" for each in live for key, _ in each.ledger.awaited)
            if not busy and (self.tasks(run) or self.approvals(run) or not timed):
                return
            await changed.wait()


def _executes(run: Run) -> bool:
    """Whether something is done for ``run`` beyond waiting for a run that it started."""
    waiting = sum(not each.done.is_set() and each.id.startswith("call-") for each in run.started)
    return len(run.work) > waiting


def _due(event: Event, now: datetime) -> str | None:
    """Return the ``fireAt`` of the timer that ``event`` starts, ``None`` when it starts none."""
    match event:
        case EventTimerStarted(at=str() as at):
            return at
        case EventTimerStarted(duration=int() as duration):
            return instants.write(instants.after(now, duration))
        case EventStepRetryScheduled(delay=delay):
            return instants.write(instants.after(now, delay))
        case _:
            return None


def _outstanding(run: Run) -> list[Event]:
    """Return the events of the history whose commands still have to be carried out."""
    started, program = run.events[0], run.place.program
    assert isinstance(started, EventRunStarted)  # noqa: S101 - the first event of a history
    initial = initial_state(program, started)
    state = State(started, program.steps, ABSENT if isinstance(initial, RunError) else initial)
    for event in run.events[1:]:
        state.apply(event)
    found: list[Event] = []
    for event in run.events:
        match event:
            case EventSubprocessStarted() | EventSubprocessCancelRequested():
                # A child run that ended in the meantime is found ended.
                found.append(event)
            case EventStepScheduled():
                at = state.activations[event.activation]
                if at.active and at.attempt == event.attempt and not at.attempt_failed:
                    found.append(event)
            case EventTimerStarted() | EventStepRetryScheduled():
                if run.ledger.asked(timer_key(event.timer)) is event:
                    found.append(event)
            case (
                EventAgentModelCallRequested()
                | EventAgentToolCallRequested()
                | EventAgentGuardrailRequested()
            ):
                active = state.activations[event.activation].active
                if active and run.ledger.asked(call_key(event)) is event:
                    found.append(event)
            case _:
                continue
    return found


def _without_kind(pin: RunPin) -> JsonObject:
    return {name: value for name, value in model_json(pin).items() if name != "kind"}


def _input_of(events: list[Event], activation: str) -> JsonValue:
    """Return the input of a step: that of its first attempt, which every attempt has."""
    return next(
        event.input
        for event in events
        if isinstance(event, EventStepScheduled) and event.activation == activation
    )


def _environment_of(events: list[Event]) -> str:
    started = events[0]
    assert isinstance(started, EventRunStarted)  # noqa: S101 - the first event of a history
    return started.environment


def _start_of_child(run: Run, event: EventSubprocessStarted) -> JsonObject:
    """Return the members of the ``run.started`` of the child run that ``event`` starts."""
    pins: list[JsonValue] = [model_json(pin) for pin in run.place.program.reached(event.process)]
    return {
        "runId": event.run_id,
        "process": _without_kind(event.process),
        "input": _input_of(run.events, event.activation),
        "pins": pins,
        "environment": _environment_of(run.events),
        "parent": {
            "runId": run.id,
            "activation": event.activation,
            "attempt": event.attempt,
            "mode": event.mode,
        },
    }


def _child_members(activation: str, attempt: int, run: str, result: JsonObject) -> JsonObject:
    kind = "subprocess.failed" if "error" in result else "subprocess.completed"
    return {"type": kind, "activation": activation, "attempt": attempt, "runId": run, **result}


def _form(run: Run, activation: str) -> JsonValue:
    program = run.place.program
    step = program.steps[parse_activation(activation).step]
    found = declared(program.context, program.process, f"{step.pointer}/form")
    return None if found is None else found.schema
