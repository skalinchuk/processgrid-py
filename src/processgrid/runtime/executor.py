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

The history of a run is reduced (``E-RED-2``) as soon as the run has ended. When the run that
started it needs its result, the final event alone is kept in full, beside the history, until it is
recorded there: an engine that stopped between the two finds it. What leaves the store is reduced
all the time.

A run has ended for others only when what it handed over is theirs: a child run that it starts, or
asks to be cancelled, has that in its own history by then. So nothing that the history of an ended
run asked for is lost with it.
"""

import asyncio
import logging
from collections.abc import (
    Awaitable,
    Callable,
    Coroutine,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import NamedTuple, cast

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
from processgrid.runtime.called import CALLED, CalledRun, agent_run, called_run, called_runs
from processgrid.runtime.capture import Capture, reduce
from processgrid.runtime.conversation import agent_request
from processgrid.runtime.deployment import Bindings, Deployment
from processgrid.runtime.failures import describe, error_json
from processgrid.runtime.jsondata import NotJsonError, copied, json_data
from processgrid.runtime.ledger import (
    Key,
    Ledger,
    call_key,
    child_key,
    step_key,
    timer_key,
)
from processgrid.runtime.people import Approval, People, Task, TaskError, approval_id
from processgrid.runtime.redaction import Redactor
from processgrid.runtime.skills import Invocation, Place, Skills, pinned_manifest

_LOG = logging.getLogger("processgrid")
_EVENT = "schemas/semantics/event.schema.json"


CLOSED = "the engine was closed"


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
    needed: Key | None = None
    """What the run that started it waits for, when that is the result of this one. The final event
    is kept in full until it is recorded there."""
    handing: set[asyncio.Task[object]] = field(default_factory=set["asyncio.Task[object]"])
    """The tasks that create its child runs, or ask them to be cancelled."""
    reduced: bool = False
    """Whether the history in the store is reduced."""
    owing: bool = False
    """Whether a detached run could not be created: its input is only in the history of this one."""
    kept: bool = False
    """Whether the store keeps the final event in full beside the history."""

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


class _UnreadError(EngineError):
    """The store did not say whether it has a run, or what became of it."""


class _Stored(NamedTuple):
    """The history of a run as the store has it."""

    events: tuple[Event, ...]
    """With the final event in full as long as the store keeps that for another run."""
    reduced: bool
    kept: bool


@dataclass(frozen=True, slots=True)
class _Origin:
    """Where a run comes from: what it executes, and the run that started it, if one did."""

    deployment: Deployment
    manifests: Manifests
    bindings: Bindings
    holder: Run | None = None
    needed: Key | None = None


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
        self._closing = False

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
        """Create the run ``run`` of ``process`` with the input ``given``, which is valid.

        ``ValueError`` when it is not valid any more without the values of secrets.
        """
        clean = self._redactor.value(given)
        if clean != given and not deployment.admits_input(process, clean):
            raise ValueError("the input is not of the input type without the secret in it")
        members: JsonObject = {
            "runId": run,
            "process": model_json(deployment.process_pin(process)),
            "input": clean,
            "pins": list[JsonValue](deployment.resolutions(process)),
            "environment": deployment.environment.name,
        }
        await self._create(_own(deployment), members)

    async def _create(self, origin: _Origin, members: JsonObject) -> Run:
        """Record ``run.started`` with ``members`` in a new history, and react to it."""
        event = self._external({"type": "run.started", **members}, [])
        run = self._hold(origin, event)
        await self._uncancelled(run, self._begin(origin, run, event))
        if self._closing:
            # It is in the store, for the next engine.
            raise EngineError(CLOSED)
        return run

    def _hold(self, origin: _Origin, started: Event) -> Run:
        """Hold the run that ``started`` begins, also among those that its holder started.

        Nothing is awaited before: from here on whoever gives the run up finds it.
        """
        # A history begins with run.started.
        assert isinstance(started, EventRunStarted)  # noqa: S101 - see above
        identifier = started.run_id
        if self._closing:
            raise EngineError(CLOSED)
        if identifier in self._runs:
            raise EngineError(f"the engine has a run '{identifier}' already")
        place = Place(origin.manifests.program(started), origin.deployment, origin.bindings)
        needed = origin.needed or _needed(started)
        if identifier.startswith(CALLED) and identifier in self._unwanted:
            needed = None
        run = self._runs[identifier] = Run(identifier, place, origin.manifests, needed=needed)
        if origin.holder is not None:
            origin.holder.started.append(run)
        return run

    async def _begin(self, origin: _Origin, run: Run, event: Event) -> Exception | None:
        async with run.lock:
            try:
                await self._append(run, [event])
            except Exception as problem:
                # The store refused the first event: there is no such run.
                del self._runs[run.id]
                if origin.holder is not None:
                    origin.holder.started.remove(run)
                run.broken = problem
                run.done.set()
                return problem
            await self._guarded(run, self._react(run))
            if run.id in self._unwanted:
                await self._guarded(run, self._ask_to_cancel(run))
        return None

    async def resume(self, deployment: Deployment, identifier: str) -> None:
        """Take up the run ``identifier`` from its history in the store (``C-APPLY-8``).

        ``EngineError`` when ``deployment`` does not have the very content that the run is pinned
        to (``I-DECIDE-5``). The secrets of its connections are resolved before: what is recorded
        from now on may hold one that was resolved for the run before the engine stopped
        (``E-RED-1``).
        """
        stored = await self._stored(identifier)
        if not stored.events:
            raise UnknownRunError(f"the store has no run '{identifier}'")
        _check_pins(deployment, stored.events[0])
        await self._skills.resolve(deployment, deployment.bindings)
        self._resume(_own(deployment), stored)

    async def _stored(self, identifier: str) -> _Stored:
        history = read_history(await self._store.read(identifier))
        reduced = any(_is_reduced(event) for event in history)
        result = await self._store.result(identifier) if reduced else None
        if result is None:
            return _Stored(history, reduced, kept=False)
        return _Stored((*history[:-1], read_event(result)), reduced, kept=True)

    def _resume(self, origin: _Origin, stored: _Stored) -> Run:
        run = self._hold(origin, stored.events[0])
        run.events = list(stored.events)
        for event in stored.events:
            run.ledger.record(event)
        if run.ledger.ended:
            run.reduced, run.kept = stored.reduced, stored.kept
            self._spawn(run, self._end_again(run, stored.events))
        else:
            self._spawn(run, self._take_up(run))
        return run

    async def _take_up(self, run: Run) -> None:
        async with run.lock:
            outstanding = _outstanding(run)
            for event in outstanding:
                await self._perform(run, event)
            history = list(run.events)
            # The engine may have stopped before it reacted to the last event (E-ORD-2).
            await self._react(run)
            if run.id in self._unwanted:
                await self._ask_to_cancel(run)
            # What the reaction gave up did not begin: its runs are still to be cancelled.
            waited = {e.sequence for e in outstanding if _delivery(e) in (None, *run.deliveries)}
            settled = [event for event in history if event.sequence not in waited]
            if not run.ledger.ended:
                self._hand(run, self._take_up_below(run, settled))
                return
        # Nothing waits for what is handed over now; it is done again when it is not finished.
        await self._take_up_below(run, settled)

    async def _end_again(self, run: Run, history: tuple[Event, ...]) -> None:
        """Do what the history of ``run``, which has ended, asked for and was not done.

        The engine may have stopped after it recorded the end, and before a child run was created
        or asked to be cancelled (``C-APPLY-4``).
        """
        await self._take_up_below(run, history)
        async with run.lock:
            await self._end(run, history[-1])

    async def _take_up_below(self, run: Run, events: Iterable[Event]) -> None:
        """Take up the runs that ``events`` started, for which ``run`` waits no more.

        One that has ended may have started others, which go on. A call that was given up has a run
        that is to be cancelled, if it has not ended.
        """
        place = run.place
        for event in events:
            try:
                match event:
                    case EventSubprocessStarted(mode=mode):
                        # A child that a run waited for is of no use to it any more.
                        detached = mode == "detached"
                        members = _start_of_child(run, run.events, event) if detached else None
                        await self._start_child(run, event, members)
                        child = self._runs.get(event.run_id)
                        if child is not None and not detached and not child.ledger.ended:
                            await self._cancel_child(child.id)
                    case EventSubprocessCancelRequested():
                        origin = _Origin(
                            place.deployment, run.manifests, place.bindings, holder=run
                        )
                        await self._found(run, event.run_id, origin)
                        await self._cancel_child(event.run_id)
                    case _:
                        for call in _calls_of(run, event):
                            await self._take_up_call(run, call)
            except Exception as problem:
                _LOG.error(
                    "a run that %s started is not taken up: %s", run.id, type(problem).__name__
                )

    async def _take_up_call(self, run: Run, call: CalledRun) -> None:
        origin = _Origin(run.place.deployment, run.manifests, call.bindings, holder=run)
        found = await self._found(run, call.id, origin, call.pin)
        if found is None:
            return
        if not found.ledger.ended:
            await self._cancel_child(call.id)
        await self._release(found)

    async def outcome(self, run: Run) -> Event:
        """Wait for the end of ``run`` and return its final event.

        Its payload is in full, except for a run that had ended and was reduced before it was taken
        up; then the event says so in ``redacted``.
        """
        await run.done.wait()
        self._check_whole(run)
        # A run is done when it is broken or has ended.
        assert run.final is not None  # noqa: S101 - see above
        return run.final

    def _check_whole(self, run: Run) -> None:
        """Raise ``EngineError`` when the engine cannot go on with ``run``."""
        if run.broken is not None:
            reason = self._redactor.text(f"{type(run.broken).__name__}: {run.broken}")
            raise EngineError(f"the engine cannot go on with the run {run.id}: {reason}")

    async def history(self, run: Run) -> list[JsonObject]:
        """Return a copy of the history of ``run``, reduced as its environment says."""
        async with run.lock:
            events = await self._store.read(run.id)
            if run.reduced:
                return list(events)
            return [reduce(event, run.capture) for event in events]

    async def close(self) -> None:
        """Stop everything that still executes; the runs stay where they are.

        From the first moment on nothing is recorded any more, and no run is begun or taken up.
        """
        self._closing = True
        runs = list(self._runs.values())
        for run in runs:
            if not run.done.is_set() and run.broken is None:
                run.broken = EngineError(CLOSED)
        for run in runs:
            try:
                await self._stop(run)
            except Exception as problem:
                _LOG.error("a timer of %s is not cancelled: %s", run.id, _name(problem))
        cancelled: set[asyncio.Task[object]] = set()
        loop = asyncio.get_running_loop()
        # Code that does not heed its cancellation is left behind.
        until = loop.time() + 1
        while left := {task for run in runs for task in run.work} - {asyncio.current_task()}:
            for task in left - cancelled:
                task.cancel()
            cancelled |= left
            if loop.time() >= until:
                break
            await asyncio.wait(
                left, timeout=until - loop.time(), return_when=asyncio.FIRST_COMPLETED
            )
        for run in runs:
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
        read_event(complete)

    def _said(self, members: JsonObject, **said: object) -> JsonObject:
        """Return the event of ``members`` and of what a caller said, which may be anything.

        ``ValueError`` when that is not what the event may hold. The run knows nothing of it yet,
        so a mistake of the caller is never one of the run. What is ``ABSENT`` is left out.
        """
        found = dict(members)
        for name, value in said.items():
            if value is ABSENT:
                continue
            try:
                found[name] = self._redactor.value(json_data(value))
            except NotJsonError as problem:
                raise ValueError(f"the {name} of {members['type']} holds {problem}") from None
        self._check(found)
        return found

    async def record(
        self, run: Run, members: JsonObject, check: Callable[[], None] | None = None
    ) -> bool:
        """Record the external event ``members`` and apply what follows; whether it was recorded.

        It is not when the history does not wait for it (``E-HIST-7``), or has ended. ``check`` may
        refuse it by raising an exception: it is called when the event would be the next one.
        """
        result = await self._uncancelled(run, self._record(run, members, check))
        return result is True

    async def _record(
        self, run: Run, members: JsonObject, check: Callable[[], None] | None
    ) -> bool | Exception:
        async with run.lock:
            if run.broken is not None:
                return False
            event = self._external(members, run.events)
            if not run.ledger.admits(event):
                return False
            if check is not None:
                try:
                    check()
                except Exception as refusal:
                    # It is the caller's, and not one of the run.
                    return refusal
            await self._append(run, [event])
            await self._react(run)
            return True

    async def _ask(self, run: Run, members: JsonObject) -> bool:
        """Record what a caller asks of ``run``; ``False`` when the run has ended, and only then."""
        recorded = await self.record(run, members)
        self._check_whole(run)
        return recorded

    async def _uncancelled[T](self, run: Run, work: Coroutine[object, object, T | Exception]) -> T:
        """Do ``work`` to its end even if the caller is cancelled, and raise what it returns.

        A change of a history is never left half done.
        """
        task = self._spawn(run, work)
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if task.cancelled() and self._closing and current and not current.cancelling():
                # Nobody cancelled the caller.
                raise EngineError(CLOSED) from None
            raise
        if isinstance(result, Exception):
            raise result
        return result  # type: ignore[return-value]  # what the work returned, as nothing was raised

    async def _append(self, run: Run, events: list[Event]) -> None:
        """Append ``events`` to the history of ``run`` in one change (``C-APPLY-1``)."""
        if self._closing:
            raise EngineError(CLOSED)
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
                try:
                    await self._perform(run, event)
                except Exception as problem:
                    # What ended stays so, whatever becomes of what it left behind.
                    if not run.ledger.ended:
                        raise
                    _LOG.error("%s is not done for %s: %s", event.type, run.id, _name(problem))
        self._notify()

    def _recorded(self, run: Run, commands: tuple[Command, ...]) -> list[Event]:
        """Return the events that record ``commands``: their members, and nothing else but these."""
        # A duration runs from the time of the clock, also when that was set back (C-APPLY-5); only
        # the time of an event is never earlier than the one before (E-HIST-10).
        time, clock = self._time(run.events), self._timers.now()
        events: list[Event] = []
        for sequence, command in enumerate(commands, start=len(run.events) + 1):
            event = recorded(command, sequence)
            filled = {"time": time}
            due = _due(event, clock)
            if due is not None:
                filled["fire_at"] = due
            events.append(event.model_copy(update=filled))
        return events

    # --- Doing what a command asks ---------------------------------------------------------------

    async def _perform(self, run: Run, event: Event) -> None:
        """Do what the command that recorded ``event`` asks of the world.

        An engine that is closing does nothing more; the next one finds it in the history.
        """
        if self._closing:
            return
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
                await self._give_up(run, event.activation)
            case EventSubprocessStarted():
                # Read now: a run that does not wait for its child may end before it is created.
                members = _start_of_child(run, run.events, event)
                self._hand(run, self._start_child(run, event, members))
            case EventSubprocessCancelRequested():
                self._hand(run, self._cancel_child(event.run_id))
            case EventRunCompleted() | EventRunFailed() | EventRunCancelled():
                await self._finish(run, event)
            case _:
                return

    def _hand(self, run: Run, work: Coroutine[object, object, None]) -> None:
        """Do ``work``, which hands something over to a child run, before ``run`` has ended."""
        task = self._spawn(run, work)
        run.handing.add(task)
        task.add_done_callback(run.handing.discard)

    async def _start_timer(self, run: Run, timer: str, due: datetime) -> None:
        async def fire() -> None:
            if self._timers.now() < due:
                # A timer never fires early, whatever the port does (C-APPLY-5).
                await self._start_timer(run, timer, due)
            else:
                await self.record(run, {"type": "timer.fired", "timer": timer})

        await self._timers.start(run.id, timer, due, fire)

    async def _give_up(self, run: Run, activation: str) -> None:
        """Stop what still executes for ``activation``, as far as it heeds it (``C-APPLY-6``)."""
        for key, task in list(run.deliveries.items()):
            if key[1] == activation:
                task.cancel()
                del run.deliveries[key]
                await self._release_called(run, key)

    async def _stop(self, run: Run) -> None:
        for key, _ in run.ledger.awaited:
            if key[0] == "timer":
                await self._timers.cancel(run.id, key[1])
        for task in run.deliveries.values():
            task.cancel()
        run.deliveries.clear()

    async def _finish(self, run: Run, event: Event) -> None:
        """Stop what executes for a run that ended with ``event``; its lock is held."""
        try:
            await self._stop(run)
        except Exception as problem:
            _LOG.error("a timer of %s is not cancelled: %s", run.id, _name(problem))
        for each in run.started:
            # Its result is recorded, or is of no use to a run that has ended.
            await self._release(each)
        handing = set(run.handing)
        if handing:
            self._spawn(run, self._end_after(run, event, handing))
        else:
            await self._end(run, event)

    async def _end_after(
        self, run: Run, event: Event, handing: "set[asyncio.Task[object]]"
    ) -> None:
        await asyncio.wait(handing)
        async with run.lock:
            await self._end(run, event)

    async def _end(self, run: Run, event: Event) -> None:
        """Reduce the history of a run that ended, and tell whoever waits for it."""
        started = run.events[0]
        await self._reduce(run, event)
        if run.needed is None:
            # It may have been given up while the history was reduced.
            await self._forget(run)
        run.final, run.events = event, []
        run.done.set()
        self._notify()
        parent = started.parent if isinstance(started, EventRunStarted) else None
        if parent is not None and parent.mode == "sync":
            holder = self._runs.get(parent.run_id)
            if holder is not None:
                self._spawn(
                    holder, self._child_ended(holder, run, parent.activation, parent.attempt)
                )

    async def _reduce(self, run: Run, final: Event) -> None:
        """Reduce the history of ``run``, which ended with ``final``; its lock is held.

        The run has ended whether that succeeds or not; it is tried again when it is taken up.
        """
        if run.reduced or run.capture == Capture() or self._closing:
            return
        if run.owing:
            _LOG.error("the history of %s stays in full: a run it started is not created", run.id)
            return
        try:
            # A store may have done it and said that it had not: nothing is reduced twice.
            events = [
                each if "redacted" in each else reduce(each, run.capture)
                for each in await self._store.read(run.id)
            ]
            kept = run.needed is not None and "redacted" in events[-1]
            run.kept = run.kept or kept
            await self._store.reduce(run.id, events, event_json(final) if kept else None)
        except Exception as problem:
            _LOG.error("the history of %s is not reduced: %s", run.id, type(problem).__name__)
        else:
            run.reduced = True

    async def _release(self, run: Run) -> None:
        """Keep the result of ``run`` no longer for the run that started it."""
        if run.needed is None:
            return
        run.needed = None
        # One that has not ended for others yet keeps none when it does.
        if run.final is not None:
            async with run.lock:
                await self._reduce(run, run.final)
                await self._forget(run)

    async def _forget(self, run: Run) -> None:
        """Have the store keep the result of ``run`` no longer; its lock is held."""
        if run.kept:
            try:
                await self._store.forget(run.id)
            except Exception as problem:
                _LOG.error("the result of %s is still kept: %s", run.id, _name(problem))
            else:
                run.kept = False

    async def _release_called(self, run: Run, key: Key) -> None:
        """Release the runs that the delivery ``key`` of ``run`` started."""
        for each in run.started:
            if each.needed == key:
                await self._release(each)

    # --- Work outside ----------------------------------------------------------------------------

    def _deliver(self, run: Run, key: Key, work: Coroutine[object, object, JsonObject]) -> None:
        """Do ``work`` and record the event it returns, unless it is given up before."""

        async def deliver() -> None:
            members = await work
            # From here on nothing cancels this task: recording its result may end what it was for.
            if run.deliveries.get(key) is task:
                del run.deliveries[key]
            await self.record(run, members)
            if run.broken is None:
                await self._release_called(run, key)

        task = self._spawn(run, deliver())
        # One that is given up before it begins never awaits its work.
        task.add_done_callback(lambda _: work.close())
        run.deliveries[key] = task

    async def _outcome_of(
        self, run: Run, key: Key, pin: RunPin, invocation: Invocation, output: str = "output"
    ) -> JsonObject:
        """Run the skill of ``pin``, and return its output or its error as members of an event.

        ``key`` is that of the delivery.
        """
        place = run.place
        callee = Callee(pin, pinned_manifest(place.program, pin))

        async def nested(place: Place, pin: RunPin, work: Invocation) -> JsonValue:
            return await self._nested(run, key, place, pin, work)

        try:
            return {output: await self._skills.invoke(place, callee, invocation, nested)}
        except TypedError as failure:
            return {"error": error_json(failure, self._redactor)}

    async def _step(self, run: Run, event: EventStepScheduled, key: str) -> JsonObject:
        about: JsonObject = {"activation": event.activation, "attempt": event.attempt}
        await self.record(run, {"type": "step.started", **about})
        # A step that is delivered has a skill.
        assert event.uses is not None  # noqa: S101 - see above
        work = Invocation(event.input, key, event.attempt)
        about_it = step_key(event.activation, event.attempt)
        result = await self._outcome_of(run, about_it, event.uses, work)
        kind = "step.failed" if "error" in result else "step.completed"
        return {"type": kind, **about, **result}

    async def _tool_call(self, run: Run, event: EventAgentToolCallRequested) -> JsonObject:
        work = Invocation(event.arguments, event.idempotency_key)
        result = await self._outcome_of(run, call_key(event), event.skill, work)
        kind = "agent.tool-call-failed" if "error" in result else "agent.tool-call-completed"
        about: JsonObject = {
            "activation": event.activation,
            "turn": event.turn,
            "index": event.index,
        }
        return {"type": kind, **about, **result}

    async def _guardrail(self, run: Run, event: EventAgentGuardrailRequested) -> JsonObject:
        work = Invocation(event.value, event.idempotency_key)
        result = await self._outcome_of(run, call_key(event), event.skill, work, "verdict")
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
            response = await self._call_model(run, event)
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

    async def _call_model(self, run: Run, event: EventAgentModelCallRequested) -> JsonObject:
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
        self, run: Run, event: EventSubprocessStarted, members: JsonObject | None
    ) -> None:
        """Create the child run, or take it up when the store has it (``C-APPLY-9``).

        ``members`` are those of its ``run.started``; without them it is not created.
        """
        origin = _Origin(run.place.deployment, run.manifests, run.place.bindings, holder=run)
        try:
            child = await self._found(run, event.run_id, origin)
            if child is None:
                if members is None:
                    return
                child = await self._create(origin, members)
        except _UnreadError:
            # It may have ended: this is no failure of the step, and a later engine reads it.
            if event.mode == "sync":
                raise
            run.owing = True
            return
        except Exception as problem:
            _LOG.warning("the run %s was not created: %s", event.run_id, type(problem).__name__)
            run.owing = event.mode == "detached" or run.owing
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
        if child.final is not None and event.mode == "sync":
            await self._child_ended(run, child, event.activation, event.attempt)
        self._notify()

    async def _found(
        self, run: Run, identifier: str, origin: _Origin, pin: RunPin | None = None
    ) -> Run | None:
        """Return the run ``identifier`` that ``run`` started before, if the engine has it.

        One that only the store has is taken up. ``pin`` is what it was called for; the process of
        an agent is made again.
        """
        stored = None
        if identifier not in self._runs:
            try:
                stored = await self._stored(identifier)
            except Exception as problem:
                _LOG.error("the run %s cannot be read: %s", identifier, _name(problem))
                raise _UnreadError(f"the run {identifier} cannot be read") from None
        child = self._runs.get(identifier)
        if child is None:
            if stored is None or not stored.events:
                return None
            first = stored.events[0]
            if pin is not None and pin.kind == "Agent" and isinstance(first, EventRunStarted):
                made = agent_run(origin.deployment, pin, [], first.input)
                origin = replace(origin, manifests=made.manifests)
            return self._resume(origin, stored)
        # It was taken up by itself.
        if child not in run.started:
            run.started.append(child)
        child.needed = origin.needed or child.needed
        return child

    async def _child_ended(self, run: Run, child: Run, activation: str, attempt: int) -> None:
        """Record the end of ``child`` in ``run`` (``C-APPLY-10``)."""
        if run.ledger.asked(child_key(activation, attempt)) is not None:
            _check_in_full(child)
            await self._record_end(run, child, activation, attempt)
        # A run that cannot go on does not have the result: another engine needs it.
        if run.broken is None:
            await self._release(child)

    async def _record_end(self, run: Run, child: Run, activation: str, attempt: int) -> None:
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

    async def _cancel_child(self, child: str) -> None:
        """Ask the child run to be cancelled, once, unless it has ended (``C-APPLY-11``)."""
        self._unwanted.add(child)
        found = self._runs.get(child)
        # One that is still being read or created is cancelled as soon as it is there.
        if found is not None:
            await self._uncancelled(found, self._cancelled(found))

    async def _cancelled(self, run: Run) -> None:
        async with run.lock:
            await self._ask_to_cancel(run)

    async def _ask_to_cancel(self, run: Run) -> None:
        """Record that ``run`` is to be cancelled, unless that is recorded; its lock is held."""
        asked = any(isinstance(event, EventRunCancelRequested) for event in run.events)
        if run.broken is None and not run.ledger.ended and not asked:
            await self._append(run, [self._external({"type": "run.cancel-requested"}, run.events)])
            await self._react(run)

    async def _abandon(self, identifier: str) -> None:
        """Cancel the run of a call that was given up; nobody needs its result."""
        await self._cancel_child(identifier)
        found = self._runs.get(identifier)
        if found is not None:
            await self._release(found)

    async def _nested(
        self, run: Run, key: Key, place: Place, pin: RunPin, invocation: Invocation
    ) -> JsonValue:
        """Run the agent or the process of ``pin`` in a run of its own, and return its output.

        The identifier of the run is made of the idempotency key and the attempt, so a delivery
        that is repeated finds the run of the first one. ``key`` is that of the delivery.
        """
        given_input = self._redactor.value(invocation.input)
        if given_input != invocation.input and not place.program.admits_input(
            pinned_manifest(place.program, pin), given_input
        ):
            raise TypedError(
                "input-invalid",
                f"The input of '{pin.name}' is not of its input type without the secret in it.",
            )
        identifier = called_run(invocation.key, invocation.attempt)
        manifests, process, part = run.manifests, pin, None
        pins: list[JsonValue] = [model_json(each) for each in place.program.reached(pin)]
        if pin.kind == "Agent":
            made = agent_run(place.deployment, pin, pins, given_input)
            manifests, process, pins, part = made.manifests, made.process, made.pins, made.member
        members: JsonObject = {
            "runId": identifier,
            "process": _without_kind(process),
            "input": given_input,
            "pins": pins,
            "environment": place.deployment.environment.name,
        }
        origin = _Origin(place.deployment, manifests, place.bindings, holder=run, needed=key)
        try:
            # Given up while the run is read or created, that is done to its end: what is in the
            # store then is cancelled.
            child = await self._uncancelled(run, self._called(run, origin, members))
            final = await self._outcome_of_call(run, child)
        except asyncio.CancelledError:
            # A call that the engine only stops is delivered again after a restart.
            if not self._closing and run.broken is None:
                self._unwanted.add(identifier)
                self._spawn(run, self._abandon(identifier))
            raise
        match final:
            case EventRunCompleted():
                output = final.output
                # With a part, the output is the object that the process was made to return.
                return output if part is None else cast("JsonObject", output)[part]
            case EventRunFailed():
                error = final.error
                raise TypedError(error.type, error.message, given(error, "payload"))
            case _:
                raise TypedError("cancelled", f"The run of '{pin.name}' was cancelled.")

    async def _outcome_of_call(self, run: Run, child: Run) -> Event:
        """Return the final event of ``child``; ``run`` cannot go on when it cannot."""
        try:
            final = await self.outcome(child)
            _check_in_full(child)
        except EngineError as problem:
            # No failure of the step, which a retry or onError would hide.
            await self._break(run, problem)
            raise
        return final

    async def _called(self, run: Run, origin: _Origin, members: JsonObject) -> Run | Exception:
        """Return the run of a call, which is taken up or created."""
        identifier = str(members["runId"])
        try:
            child = await self._found(run, identifier, origin)
            if child is None:
                if identifier in self._unwanted:
                    return EngineError(f"the run '{identifier}' was given up")
                child = await self._create(origin, members)
        except _UnreadError as problem:
            # No failure of the step: the run may have ended, and a later engine reads it.
            await self._break(run, problem)
            return problem
        except Exception as problem:
            return problem
        self._notify()
        return child

    # --- People and signals ----------------------------------------------------------------------

    def _people(self, run: Run) -> People:
        return People(run.place.deployment.principals, self._groups)

    async def signal(
        self, run: Run, name: str, payload: JsonValue | Absent, by: str | None
    ) -> bool:
        """Record that a signal was sent; ``False`` when the run has ended.

        ``ValueError`` when what is said of it is not what a signal may have.
        """
        members = self._said(
            {"type": "signal.received"},
            name=name,
            payload=payload,
            by=ABSENT if by is None else by,
        )
        return await self._ask(run, members)

    async def cancel(self, run: Run, reason: str | None, by: str | None) -> bool:
        """Record that the run is to be cancelled; ``False`` when it has ended."""
        members = self._said(
            {"type": "run.cancel-requested"},
            reason=ABSENT if reason is None else reason,
            by=ABSENT if by is None else by,
        )
        return await self._ask(run, members)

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
                each.id,
                approval_id(event),
                event.skill.name,
                tuple(event.effects),
                copied(event.arguments),
            )
            for each in run.tree
            if not each.done.is_set()
            for _, event in each.ledger.awaited
            if isinstance(event, EventAgentApprovalRequested)
        ]

    async def _act(
        self, run: Run, task: str, members: JsonObject, check: Callable[[], None]
    ) -> None:
        if not await self.record(run, members, check):
            self._check_whole(run)
            raise TaskError(f"the run {run.id} has no open task '{task}'")

    async def claim(self, run: Run, task: str, by: str) -> None:
        """Record that ``by`` claims the task."""
        members = self._said({"type": "human-task.claimed"}, activation=task, by=by)
        people = self._people(run)
        await self._act(run, task, members, lambda: people.check_claim(by, run.ledger.tasks[task]))

    async def delegate(self, run: Run, task: str, by: str, to: str) -> None:
        """Record that ``by`` hands the task to ``to``."""
        members = self._said({"type": "human-task.delegated"}, activation=task, by=by, to=to)
        people = self._people(run)
        await self._act(
            run, task, members, lambda: people.check_delegate(by, to, run.ledger.tasks[task])
        )

    async def answer(self, run: Run, task: str, answer: object, by: str) -> None:
        """Record the answer of ``by``, which must be valid against the form of the task."""
        members = self._said({"type": "human-task.answered"}, activation=task, by=by, answer=answer)
        people = self._people(run)

        def check() -> None:
            people.check_answer(by, run.ledger.tasks[task])
            step = run.place.program.steps[parse_activation(task).step]
            if not run.place.program.admits_at(f"{step.pointer}/form", members["answer"]):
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
            self._check_whole(run)
            raise TaskError(f"the run {run.id} has no open approval '{approval}'")
        asked = model_json(event)
        about: JsonObject = {
            name: asked[name]
            for name in ("activation", "turn", "index", "guardrail")
            if name in asked
        }
        why = ABSENT if reason is None else reason
        # A granted call has no reason; what is given as one is looked at all the same.
        members = self._said({"type": "agent.approval-denied", **about}, by=by, reason=why)
        if granted:
            members = self._said({"type": "agent.approval-granted", **about}, by=by)
        people = self._people(run)
        await self._act(run, approval, members, lambda: people.check_exists(by))

    # --- Tasks of the event loop -----------------------------------------------------------------

    def _spawn[T](self, run: Run, work: Coroutine[object, object, T]) -> "asyncio.Task[T | None]":
        """Do ``work`` in a task of its own, which never ends with an exception."""
        task = asyncio.create_task(self._guarded(run, work))
        run.work.add(task)

        def ended(_: object) -> None:
            # One that is cancelled before it begins never awaits its work.
            work.close()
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
        if run.ledger.ended:
            _LOG.error("something is left undone for %s: %s", run.id, _name(problem))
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


def _own(deployment: Deployment) -> _Origin:
    """Return the origin of a run that no run started."""
    return _Origin(deployment, deployment.manifests, deployment.bindings)


def _name(problem: BaseException) -> str:
    """Return what may be logged of a problem: its text may hold a payload."""
    return type(problem).__name__


def _check_pins(deployment: Deployment, started: Event) -> None:
    """Raise ``EngineError`` unless ``deployment`` is what the run began with.

    It has the environment of the run, and every content that the run is pinned to. A package may
    be changed without a new version; a run goes on with what it began with, or not.
    """
    # A history begins with run.started.
    assert isinstance(started, EventRunStarted)  # noqa: S101 - see above
    if started.environment != deployment.environment.name:
        raise EngineError(
            f"the run {started.run_id} cannot be taken up: its environment is"
            f" '{started.environment}' and not '{deployment.environment.name}'"
        )
    process = started.process
    wanted = {("Process", process.package, process.name, process.version): process.digest}
    wanted |= {(pin.kind, pin.package, pin.name, pin.version): pin.digest for pin in started.pins}
    for identity, digest in wanted.items():
        content = deployment.contents.get(identity)
        if content is None or content.digest != digest:
            kind, package, name, version = identity
            what = "is not there" if content is None else "has another content"
            raise EngineError(
                f"the run {started.run_id} cannot be taken up: the {kind} {package}/{name}"
                f" {version} that it is pinned to {what}"
            )


def _needed(started: EventRunStarted) -> Key | None:
    """Return what another run needs the run that ``started`` begins for, if it does."""
    parent = started.parent
    if parent is not None and parent.mode == "sync":
        return child_key(parent.activation, parent.attempt)
    # Which delivery waits for a call is known once the run that has it is taken up.
    return ("call", started.run_id, "") if started.run_id.startswith(CALLED) else None


def _is_reduced(event: Event) -> bool:
    return bool(getattr(event, "redacted", None))


def _check_in_full(run: Run) -> None:
    """Raise ``EngineError`` when the result of ``run`` was reduced, so that it is not there."""
    if run.final is not None and _is_reduced(run.final):
        raise EngineError(
            f"the result of the run {run.id} was reduced before the run that needs it recorded it"
        )


def _delivery(event: Event) -> Key | None:
    """Return the key of the delivery that ``event`` asks for, ``None`` when it asks for none."""
    match event:
        case EventStepScheduled():
            return step_key(event.activation, event.attempt)
        case (
            EventAgentModelCallRequested()
            | EventAgentToolCallRequested()
            | EventAgentGuardrailRequested()
        ):
            return call_key(event)
        case _:
            return None


def _calls_of(run: Run, event: Event) -> Iterator[CalledRun]:
    """Yield the runs of agents and processes that the call of ``event`` may have started."""
    program, bindings = run.place.program, run.place.bindings
    match event:
        case EventStepScheduled(invocation=invocation, uses=uses) if (
            invocation is not None and uses is not None
        ):
            callee = Callee(uses, pinned_manifest(program, uses))
            key = invocation.idempotency_key
            yield from called_runs(program, callee, key, event.attempt, bindings)
        case EventAgentToolCallRequested() | EventAgentGuardrailRequested():
            callee = Callee(event.skill, pinned_manifest(program, event.skill))
            yield from called_runs(program, callee, event.idempotency_key, 1, bindings)
        case _:
            return


def _executes(run: Run) -> bool:
    """Whether something is done for ``run`` beyond waiting for a run that it started."""
    waiting = sum(not each.done.is_set() and each.id.startswith(CALLED) for each in run.started)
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
            case EventSubprocessStarted(mode=mode):
                # A child run that ended in the meantime is found ended. One that was given up, or
                # could not be created, is not created any more.
                key = child_key(event.activation, event.attempt)
                if mode == "detached" or run.ledger.asked(key) is event:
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


def _scheduled(events: Sequence[Event], activation: str) -> EventStepScheduled:
    """Return the first attempt of a step; every attempt has its input."""
    return next(
        event
        for event in events
        if isinstance(event, EventStepScheduled) and event.activation == activation
    )


def _environment_of(events: Sequence[Event]) -> str:
    started = events[0]
    assert isinstance(started, EventRunStarted)  # noqa: S101 - the first event of a history
    return started.environment


def _start_of_child(
    run: Run, events: Sequence[Event], event: EventSubprocessStarted
) -> JsonObject | None:
    """Return the members of the ``run.started`` of the child run that ``event`` starts.

    ``events`` is the history of ``run``. ``None`` when the input was reduced in it: the run ended
    only after it had handed the child over, so there is one, or it is not to be created.
    """
    scheduled = _scheduled(events, event.activation)
    if _is_reduced(scheduled):
        return None
    pins: list[JsonValue] = [model_json(pin) for pin in run.place.program.reached(event.process)]
    return {
        "runId": event.run_id,
        "process": _without_kind(event.process),
        "input": scheduled.input,
        "pins": pins,
        "environment": _environment_of(events),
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
    return None if found is None else copied(found.schema)
