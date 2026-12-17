"""The state of a run: a fold over its history (``I-STATE``).

``State.apply`` adds one event. It says whether the event is **effective** (``I-STATE-4``): an
external event about something no longer outstanding is stale and changes nothing, and an event that
a command recorded is always applied. The state is the same whether an event was read from the
history or is that of a command emitted in this call (``I-REACT-3``).

The rules read the state through the objects here and never change them; only ``apply`` does:

- ``State``: the run, its current state value, its signals, and every activation and scope
  instance, each by its identifier and in the order in which the history first names it;
- ``Activation``: an entry of a step, with its attempt, its running timers, its task, its child
  run, the fan-out of a map or parallel step, and the calls of an agent step;
- ``Scope``: a scope instance, with the results of its steps.

The scope instance of an item or a branch is running from the entry of its first step until the
interpreter **reacts** to the event that ends it (``I-STATE-3``): the ``step.completed`` of an
``end`` step, with which it completes, or the ``step.failed`` of one or a final failure that no step
handles, with which it fails. While that event waits in the queue of a call, the scope instance is
running although no activation in it is active. One that is running when the map or parallel
activation that holds it ends is **cancelled**, and so is one whose activation is cancelled.

``State.react_to`` says how far the interpreter has reacted. The history says it too: an event that
a command recorded names in ``cause`` the event reacted to, and an event from outside comes after
every reaction to the events before it. So the state is a fold of the history; only the end that its
last event brings is still to be reacted to.
"""

from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import CelValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.interpreter.events import (
    Event,
    EventAgentApprovalDenied,
    EventAgentApprovalGranted,
    EventAgentApprovalRequested,
    EventAgentGuardrailCompleted,
    EventAgentGuardrailFailed,
    EventAgentGuardrailRequested,
    EventAgentModelCallCompleted,
    EventAgentModelCallFailed,
    EventAgentModelCallRequested,
    EventAgentToolCallCompleted,
    EventAgentToolCallFailed,
    EventAgentToolCallRequested,
    EventHumanTaskAnswered,
    EventHumanTaskCancelled,
    EventHumanTaskCreated,
    EventHumanTaskTimedOut,
    EventMapStarted,
    EventParallelStarted,
    EventRunCancelled,
    EventRunCancelRequested,
    EventRunCompleted,
    EventRunFailed,
    EventRunStarted,
    EventSignalReceived,
    EventStepCancelled,
    EventStepCompleted,
    EventStepFailed,
    EventStepRetryScheduled,
    EventStepScheduled,
    EventSubprocessCancelRequested,
    EventSubprocessCompleted,
    EventSubprocessFailed,
    EventSubprocessStarted,
    EventTimerCancelled,
    EventTimerFired,
    EventTimerStarted,
    RunGuardrail,
    cause_of,
    given,
    model_json,
)
from processgrid.core.interpreter.identifiers import (
    ROOT,
    TIMEOUT,
    child_run,
    guardrail_call,
    model_call,
    parse_activation,
    parse_scope,
    parse_timer,
    tool_call,
)
from processgrid.core.interpreter.policy import admits_retry, handler
from processgrid.core.validator.graphs import Step

type Status = Literal["active", "completed", "failed", "cancelled"]
"""Where an activation is; a scope instance is ``active`` while it is running."""

END = "end"
"""The kind of the step whose end is the end of its scope instance."""

type CallRequest = (
    EventAgentModelCallRequested
    | EventAgentToolCallRequested
    | EventAgentGuardrailRequested
    | EventAgentApprovalRequested
)
"""The event that asks for a call of an agent step, or for its approval."""

type CallResult = (
    EventAgentModelCallCompleted
    | EventAgentModelCallFailed
    | EventAgentToolCallCompleted
    | EventAgentToolCallFailed
    | EventAgentGuardrailCompleted
    | EventAgentGuardrailFailed
    | EventAgentApprovalGranted
    | EventAgentApprovalDenied
)
"""The event that answers one."""


@dataclass
class Call:
    """A call of an agent step: what asked for it, and its effective result.

    ``request`` is ``None`` for a tool call that was rejected without being made.
    """

    request: CallRequest | None
    result: CallResult | None = None


@dataclass
class ChildRun:
    """The child run of an attempt of a subprocess step (``I-STATE-7``)."""

    run: str
    attempt: int
    running: bool


@dataclass
class Activation:
    """An entry of a step in a scope instance (``I-STATE-2``)."""

    id: str
    step: Step
    scope: "Scope"
    scheduled: EventStepScheduled
    """The first ``step.scheduled``: its ``input`` and ``uses`` are those of every attempt."""
    attempt: int = 0
    """The current attempt, that of the latest ``step.scheduled``."""
    status: Status = "active"
    delivered: bool = False
    """Whether the current attempt was delivered: an invocation, or a child run that started."""
    attempt_failed: bool = False
    """Whether the current attempt has failed; while active, the activation waits for a retry."""
    timed_out: bool = False
    """Whether the timeout of the step has passed."""
    timers: list[str] = field(default_factory=list[str])
    """The running timers, in the order in which they were started (``I-STATE-5``)."""
    task_open: bool = False
    """Whether the task of a human step is open (``I-STATE-6``)."""
    child: ChildRun | None = None
    """The child run that a subprocess step started last."""
    items: tuple[JsonValue, ...] = ()
    """The items of a map step, once it fanned out."""
    branches: tuple[str, ...] = ()
    """The branches of a parallel step, once it fanned out."""
    scopes: "list[Scope]" = field(default_factory=list["Scope"])
    """The scope instances it holds, in the order in which they were entered."""
    calls: dict[str, Call] = field(default_factory=dict[str, Call])
    """The calls of an agent step by name (``call_name``), in the order of the history."""

    @property
    def kind(self) -> str:
        """The kind of the step."""
        return self.step.kind

    @property
    def active(self) -> bool:
        """Whether the activation has not ended."""
        return self.status == "active"


@dataclass
class Scope:
    """A scope instance: one execution of a graph (``I-STATE-3``)."""

    id: str
    holder: Activation | None = None
    """The map or parallel activation that holds it; ``None`` for the root."""
    index: int | None = None
    """The index of its item, in a map step."""
    branch: str | None = None
    """The name of its branch, in a parallel step."""
    status: Status = "active"
    """Running or how it ended; ``active`` while the event that ends it is still queued."""
    output: JsonValue | Absent = ABSENT
    """Its output, once it completed."""
    visits: dict[str, int] = field(default_factory=dict[str, int])
    """How often each step was entered."""
    current: Activation | None = None
    """The activation entered last, the only one that can be active."""
    results: dict[str, JsonObject] = field(default_factory=dict[str, JsonObject])
    """The entries of ``steps`` of its own steps: ``{"output": …}`` or ``{"error": …}``."""

    @property
    def active(self) -> Activation | None:
        """The active activation of the scope instance, if it has one."""
        return self.current if self.current is not None and self.current.active else None


def _about(turn: int | None, index: int | None, guardrail: RunGuardrail | None) -> str:
    """Return the name of the call that an approval is about."""
    if guardrail is not None:
        return guardrail_call(guardrail.check, guardrail.index)
    # An approval that is not about a guardrail has a turn and an index.
    assert turn is not None  # noqa: S101 - valid under the schema
    assert index is not None  # noqa: S101 - valid under the schema
    return tool_call(turn, index)


def approval_name(call: str) -> str:
    """Return the name under which ``Activation.calls`` has the approval of ``call``."""
    return f"approval of {call}"


def attempt_name(turn: int, attempt: int) -> str:
    """Return the name under which ``Activation.calls`` has an attempt of a model call."""
    return f"{model_call(turn)} attempt {attempt}"


def call_name(event: CallRequest | CallResult) -> str:
    """Return the name of the call that ``event`` is about, as ``Activation.calls`` has it.

    That is ``tool_call`` or ``guardrail_call`` of ``identifiers``, ``attempt_name`` for a model
    call, each attempt of which is a call of its own, and ``approval_name`` for an approval.
    """
    match event:
        case (
            EventAgentModelCallRequested()
            | EventAgentModelCallCompleted()
            | EventAgentModelCallFailed()
        ):
            return attempt_name(event.turn, event.attempt)
        case (
            EventAgentToolCallRequested()
            | EventAgentToolCallCompleted()
            | EventAgentToolCallFailed()
        ):
            return tool_call(event.turn, event.index)
        case (
            EventAgentGuardrailRequested()
            | EventAgentGuardrailCompleted()
            | EventAgentGuardrailFailed()
        ):
            return guardrail_call(event.guardrail.check, event.guardrail.index)
        case _:
            return approval_name(_about(event.turn, event.index, event.guardrail))


@dataclass(frozen=True, slots=True)
class _Ending:
    """The end of a scope instance, which happens in the reaction to an event."""

    sequence: int
    """The sequence of the event."""
    scope: Scope
    status: Status
    output: JsonValue | Absent


def _cancel_running(scopes: Iterable[Scope]) -> None:
    for scope in scopes:
        if scope.status == "active":
            scope.status = "cancelled"


class State:
    """The state of a run (see the module)."""

    def __init__(
        self, started: EventRunStarted, steps: Mapping[str, Step], value: JsonValue | Absent
    ) -> None:
        """Begin with ``run.started``; ``value`` is the initial state, if the process has one."""
        self.started = started
        self.value = value
        """The state of the run (``I-STATE-8``), ``ABSENT`` in a process without a state type."""
        self.ended = False
        """Whether the history has a final event (``I-STATE-1``)."""
        self.root = Scope(ROOT)
        self.scopes: dict[str, Scope] = {ROOT: self.root}
        self.activations: dict[str, Activation] = {}
        """Every activation, in the order of its first ``step.scheduled``."""
        self.signals: list[EventSignalReceived] = []
        """The effective ``signal.received``, oldest first."""
        self.consumed: set[int] = set()
        """The sequences of the signals that a wait step consumed."""
        self.converted = dict[str, CelValue]()
        """The CEL value of ``input`` once an expression has read it: it never changes."""
        self._steps = steps
        self._of_kind: defaultdict[str, list[Activation]] = defaultdict(list)
        """The activations of each kind, in the order of ``activations``."""
        self._held: defaultdict[str | None, list[Activation]] = defaultdict(list)
        """Those in the scope instances of each activation, ``None`` for the root, so ordered."""
        self._children = 0
        self._endings: deque[_Ending] = deque()

    @property
    def run(self) -> str:
        """The identifier of the run."""
        return self.started.run_id

    @property
    def next_child(self) -> str:
        """The identifier of the child run that would be started next (``E-ID-2``)."""
        return child_run(self.run, self._children + 1)

    def active(self, kind: str) -> list[Activation]:
        """Return the active activations of ``kind``, in the order of their first scheduling."""
        return [each for each in self._of_kind[kind] if each.active]

    def held(self, holder: Activation | None) -> list[Activation]:
        """Return the active activations in the scope instances that ``holder`` holds.

        They are in the order of their first scheduling. ``None`` stands for the run, which holds
        the root scope instance.
        """
        held = self._held[None if holder is None else holder.id]
        return [each for each in held if each.active]

    def scope(self, identifier: str) -> Scope:
        """Return the scope instance ``identifier``, also before its first step is entered.

        It is one of ``scopes`` only once a step was entered in it.
        """
        found = self.scopes.get(identifier)
        if found is None:
            place = parse_scope(identifier)
            holder = self.activations[place.activation]
            found = Scope(identifier, holder, place.index, place.branch)
        return found

    def result(self, scope: Scope, step: str) -> JsonObject | None:
        """Return the entry of ``steps`` for ``step``, as an expression in ``scope`` reads it.

        It is taken from the nearest scope instance that has one, ``scope`` first.
        """
        found = scope.results.get(step)
        if found is None and scope.holder is not None:
            return self.result(scope.holder.scope, step)
        return found

    # --- The fold --------------------------------------------------------------------------------

    def apply(self, event: Event) -> bool:
        """Add ``event``, and return whether it is effective; a stale event changes nothing."""
        cause = cause_of(event)
        # Nothing before an event from outside is in a queue any more.
        self.react_to(event.sequence if cause is None else cause)
        if cause is None and not self._effective(event):
            return False
        self._fold(event)
        return True

    def react_to(self, sequence: int) -> None:
        """End the scope instances that the events up to ``sequence`` end.

        The interpreter reacts to the event ``sequence``, and has reacted to those before it. A
        scope instance that was cancelled in the meantime stays cancelled.
        """
        while self._endings and self._endings[0].sequence <= sequence:
            ending = self._endings.popleft()
            if ending.scope.status == "active":
                ending.scope.status = ending.status
                ending.scope.output = ending.output

    def _effective(self, event: Event) -> bool:  # noqa: PLR0911 - one return for each row
        """Whether what the external ``event`` is about is outstanding (``I-STATE-4``)."""
        match event:
            case EventRunCancelRequested() | EventSignalReceived():
                return not self.ended
            case EventTimerFired():
                owner = self.activations.get(parse_timer(event.timer).activation)
                return owner is not None and event.timer in owner.timers
            case EventStepCompleted() | EventStepFailed():
                found = self._open(event.activation)
                return (
                    found is not None
                    and found.attempt == event.attempt
                    and not found.attempt_failed
                )
            case EventHumanTaskAnswered():
                found = self._open(event.activation)
                return found is not None and found.task_open
            case EventSubprocessCompleted() | EventSubprocessFailed():
                found = self._open(event.activation)
                child = None if found is None else found.child
                return child is not None and child.running and child.attempt == event.attempt
            case (
                EventAgentModelCallCompleted()
                | EventAgentModelCallFailed()
                | EventAgentToolCallCompleted()
                | EventAgentToolCallFailed()
                | EventAgentGuardrailCompleted()
                | EventAgentGuardrailFailed()
                | EventAgentApprovalGranted()
                | EventAgentApprovalDenied()
            ):
                found = self._open(event.activation)
                call = None if found is None else found.calls.get(call_name(event))
                return call is not None and call.result is None
            case _:
                # step.started, human-task.claimed and human-task.delegated change nothing a rule
                # reads, and no rule reacts to them.
                return True

    def _open(self, activation: str) -> Activation | None:
        found = self.activations.get(activation)
        return found if found is not None and found.active else None

    def _fold(self, event: Event) -> None:  # noqa: PLR0912 - one branch for each event
        match event:
            case EventRunCompleted() | EventRunFailed() | EventRunCancelled():
                self.ended = True
            case EventStepScheduled():
                self._scheduled(event)
            case EventStepCompleted():
                self._completed(event)
            case EventStepFailed():
                self._failed(event)
            case EventStepCancelled():
                activation = self.activations[event.activation]
                activation.status = "cancelled"
                _cancel_running([activation.scope, *activation.scopes])
            case EventStepRetryScheduled():
                self.activations[event.activation].timers.append(event.timer)
            case EventTimerStarted():
                self.activations[parse_timer(event.timer).activation].timers.append(event.timer)
            case EventTimerFired() | EventTimerCancelled():
                timer = parse_timer(event.timer)
                activation = self.activations[timer.activation]
                activation.timers.remove(event.timer)
                if timer.purpose == TIMEOUT and isinstance(event, EventTimerFired):
                    activation.timed_out = True
            case EventSignalReceived():
                self.signals.append(event)
            case EventHumanTaskCreated():
                self.activations[event.activation].task_open = True
            case EventHumanTaskAnswered() | EventHumanTaskTimedOut() | EventHumanTaskCancelled():
                self.activations[event.activation].task_open = False
            case EventMapStarted():
                self.activations[event.activation].items = event.items
            case EventParallelStarted():
                self.activations[event.activation].branches = event.branches
            case _:
                self._fold_outside(event)

    def _fold_outside(self, event: Event) -> None:
        """Fold an event about a child run or a call of an agent step."""
        match event:
            case EventSubprocessStarted():
                self._children += 1
                activation = self.activations[event.activation]
                activation.delivered = True
                activation.child = ChildRun(event.run_id, event.attempt, event.mode == "sync")
            case (
                EventSubprocessCompleted()
                | EventSubprocessFailed()
                | EventSubprocessCancelRequested()
            ):
                child = self.activations[event.activation].child
                # A result is effective, and a cancellation emitted, only for a child run.
                assert child is not None  # noqa: S101 - see above
                child.running = False
            case (
                EventAgentModelCallRequested()
                | EventAgentToolCallRequested()
                | EventAgentGuardrailRequested()
                | EventAgentApprovalRequested()
            ):
                self.activations[event.activation].calls[call_name(event)] = Call(event)
            case (
                EventAgentModelCallCompleted()
                | EventAgentModelCallFailed()
                | EventAgentToolCallCompleted()
                | EventAgentToolCallFailed()
                | EventAgentGuardrailCompleted()
                | EventAgentGuardrailFailed()
                | EventAgentApprovalGranted()
                | EventAgentApprovalDenied()
            ):
                calls = self.activations[event.activation].calls
                calls.setdefault(call_name(event), Call(None)).result = event
            case _:  # pragma: no mutate - no other event changes the state
                pass

    def _scheduled(self, event: EventStepScheduled) -> None:
        known = self.activations.get(event.activation)
        if known is None:
            frame = parse_activation(event.activation)
            scope = self.scope(frame.scope)
            if scope.id not in self.scopes:
                # Only an item or a branch begins later than the run.
                assert scope.holder is not None  # noqa: S101 - see above
                scope.holder.scopes.append(scope)
                self.scopes[scope.id] = scope
            known = Activation(event.activation, self._steps[frame.step], scope, event)
            scope.visits[frame.step] = frame.visit
            scope.current = known
            self.activations[event.activation] = known
            self._of_kind[known.kind].append(known)
            self._held[None if scope.holder is None else scope.holder.id].append(known)
        known.attempt = event.attempt
        known.attempt_failed = False
        known.delivered = event.invocation is not None

    def _completed(self, event: EventStepCompleted) -> None:
        activation = self.activations[event.activation]
        activation.status = "completed"
        _cancel_running(activation.scopes)
        scope = activation.scope
        output = given(event, "output")
        if output is not ABSENT:
            scope.results[activation.step.id] = {"output": output}
        state = given(event, "state")
        if state is not ABSENT:
            self.value = state
        if event.signal is not None:
            self.consumed.add(event.signal)
        if activation.kind == END:
            self._endings.append(_Ending(event.sequence, scope, "completed", output))

    def _failed(self, event: EventStepFailed) -> None:
        activation = self.activations[event.activation]
        activation.attempt_failed = True
        if (
            activation.delivered
            and not activation.timed_out
            and admits_retry(activation.step, event.attempt, event.error.type)
        ):
            # The failure is retried (I-RETRY-2): the activation stays active.
            return
        activation.status = "failed"
        _cancel_running(activation.scopes)
        scope = activation.scope
        scope.results[activation.step.id] = {"error": model_json(event.error)}
        if handler(activation.step) is None:
            self._endings.append(_Ending(event.sequence, scope, "failed", ABSENT))
