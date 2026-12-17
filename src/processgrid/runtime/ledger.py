"""What a history still waits for (``E-HIST-4``, ``E-HIST-7``, ``E-HIST-9``).

The interpreter decides which results still matter; the ledger says which the engine may record at
all. A result of an attempt that was given up, such as one after a timeout, is recorded as long as
the run has not ended, so the ledger is not the state of the interpreter.
"""

from dataclasses import dataclass, replace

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
    EventRunCancelled,
    EventRunCompleted,
    EventRunFailed,
    EventStepCancelled,
    EventStepCompleted,
    EventStepFailed,
    EventStepRetryScheduled,
    EventStepScheduled,
    EventSubprocessCompleted,
    EventSubprocessFailed,
    EventSubprocessStarted,
    EventTimerCancelled,
    EventTimerFired,
    EventTimerStarted,
    is_external,
)
from processgrid.core.interpreter.state import CallRequest, CallResult, call_name
from processgrid.core.model._generated import (
    EventHumanTaskClaimed,
    EventHumanTaskDelegated,
    EventHumanTaskEscalated,
    EventStepStarted,
)

type Key = tuple[str, str, str]
"""What a result is about: ``step``, ``call``, ``child``, ``timer`` or ``task``, and which one."""

FINAL = (EventRunCompleted, EventRunFailed, EventRunCancelled)
"""The events that end a run."""


@dataclass(frozen=True, slots=True)
class OpenTask:
    """A task for people that is not closed."""

    created: EventHumanTaskCreated
    assignees: tuple[str, ...]
    claimant: str | None = None


def step_key(activation: str, attempt: int) -> Key:
    """Return the key of the result of an attempt of a skill step."""
    return ("step", activation, str(attempt))


def call_key(event: CallRequest | CallResult) -> Key:
    """Return the key of the result of a call of an agent step, or of the decision on one."""
    return ("call", event.activation, call_name(event))


def child_key(activation: str, attempt: int) -> Key:
    """Return the key of the end of the child run of an attempt."""
    return ("child", activation, str(attempt))


def timer_key(timer: str) -> Key:
    """Return the key of the firing of a timer."""
    return ("timer", timer, "")


class Ledger:
    """What the events recorded so far ask for and have not been given."""

    def __init__(self) -> None:
        """Begin with an empty history."""
        self.ended = False
        self.tasks: dict[str, OpenTask] = {}
        """The open tasks by their activations, in the order in which they were created."""
        self._awaited: dict[Key, Event] = {}

    def asked(self, key: Key) -> Event | None:
        """Return the event that asked for the result ``key``, ``None`` when none is awaited."""
        return self._awaited.get(key)

    @property
    def awaited(self) -> tuple[tuple[Key, Event], ...]:
        """Every result that is awaited, with the event that asked for it, oldest first."""
        return tuple(self._awaited.items())

    def admits(self, event: Event) -> bool:
        """Whether ``event``, an external one, may be recorded now.

        Who may act on a task is not looked at here.
        """
        if self.ended:
            return False
        match event:
            case EventStepStarted():
                return step_key(event.activation, event.attempt) in self._awaited
            case EventHumanTaskClaimed() | EventHumanTaskDelegated() | EventHumanTaskAnswered():
                return event.activation in self.tasks
            case _:
                key = _result_of(event)
                return key is None or key in self._awaited

    def record(self, event: Event) -> None:
        """Take in ``event``, the next of the history."""
        self.ended = self.ended or isinstance(event, FINAL)
        key = _result_of(event)
        if key is not None:
            self._awaited.pop(key, None)
        asked = _asked_by(event)
        if asked is not None:
            self._awaited[asked] = event
        if isinstance(event, (EventStepFailed, EventStepCancelled)):
            # Nobody is asked any more to approve a call of a step that was given up.
            for waiting, request in self.awaited:
                about = isinstance(request, EventAgentApprovalRequested)
                if about and waiting[1] == event.activation:
                    del self._awaited[waiting]
        self._task(event)

    def _task(self, event: Event) -> None:
        match event:
            case EventHumanTaskCreated():
                self.tasks[event.activation] = OpenTask(event, tuple(event.assignees))
            case EventHumanTaskClaimed():
                self._claimed(event.activation, event.by)
            case EventHumanTaskDelegated():
                self._claimed(event.activation, event.to)
            case EventHumanTaskEscalated():
                task = self.tasks[event.activation]
                self.tasks[event.activation] = OpenTask(task.created, tuple(event.assignees))
            case EventHumanTaskAnswered() | EventHumanTaskTimedOut() | EventHumanTaskCancelled():
                del self.tasks[event.activation]
            case _:
                return

    def _claimed(self, activation: str, by: str) -> None:
        self.tasks[activation] = replace(self.tasks[activation], claimant=by)


def _asked_by(event: Event) -> Key | None:
    """Return the key of the result that ``event`` asks for, ``None`` when it asks for none."""
    match event:
        case EventStepScheduled() if event.invocation is not None:
            return step_key(event.activation, event.attempt)
        case EventTimerStarted() | EventStepRetryScheduled():
            return timer_key(event.timer)
        case EventSubprocessStarted() if event.mode == "sync":
            return child_key(event.activation, event.attempt)
        case (
            EventAgentModelCallRequested()
            | EventAgentToolCallRequested()
            | EventAgentGuardrailRequested()
            | EventAgentApprovalRequested()
        ):
            return call_key(event)
        case _:
            return None


def _result_of(event: Event) -> Key | None:
    """Return the key of the result that ``event`` gives, ``None`` when it gives none."""
    match event:
        case EventStepCompleted() | EventStepFailed() if is_external(event):
            return step_key(event.activation, event.attempt)
        case EventTimerFired() | EventTimerCancelled():
            return timer_key(event.timer)
        case EventSubprocessCompleted() | EventSubprocessFailed():
            return child_key(event.activation, event.attempt)
        case (
            EventAgentModelCallCompleted()
            | EventAgentModelCallFailed()
            | EventAgentToolCallCompleted()
            | EventAgentToolCallFailed()
            | EventAgentGuardrailCompleted()
            | EventAgentGuardrailFailed()
            | EventAgentApprovalGranted()
            | EventAgentApprovalDenied()
        ) if is_external(event):
            return call_key(event)
        case _:
            return None
