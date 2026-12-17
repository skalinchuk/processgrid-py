"""One call of the interpreter: the queue of events to react to, and the commands emitted.

A rule emits a command with ``Reaction.emit``. The command gets the sequence of the event being
reacted to as its ``cause``, and the event it will record goes into the state at once and to the
end of the queue (``I-REACT-2``, ``I-REACT-3``).

Two limits stop a call (``I-REACT-5``, ``I-REACT-6``): a step entered too often in one scope
instance, and an identifier longer than its bound. A rule that meets one is left by the exception
``Stopped``, which ``decide`` turns into the end of the run; no rule catches it.
"""

import itertools
from collections import defaultdict, deque
from typing import Literal

from processgrid.core.interpreter.commands import Command, cancel_timer, caused, recorded
from processgrid.core.interpreter.events import Event
from processgrid.core.interpreter.identifiers import ACTIVATION_BOUND, KEY_BOUND, TIMER_BOUND
from processgrid.core.interpreter.manifests import Program
from processgrid.core.interpreter.registry import Kinds
from processgrid.core.interpreter.state import Activation, State

ENTRIES = 1000
"""How often one step may be entered in one scope instance in one call (``I-REACT-5``)."""

type Limit = Literal["loop-limit-exceeded", "limit-exceeded"]
"""The error type of a limit."""


class Stopped(Exception):  # noqa: N818 - a limit of the specification, not a failure of the engine
    """Stops the call with an error of type ``limit``."""

    def __init__(self, limit: Limit) -> None:
        """Name the type of the error the run fails with."""
        super().__init__(limit)
        self.limit: Limit = limit


def _within_bounds(command: Command) -> bool:
    """Whether every identifier of ``command`` that has a bound is within it (``I-REACT-6``)."""
    identifiers = (
        (command, "activation", ACTIVATION_BOUND),
        (command, "timer", TIMER_BOUND),
        (command, "idempotency_key", KEY_BOUND),
        (getattr(command, "invocation", None), "idempotency_key", KEY_BOUND),
    )
    return all(len(getattr(holder, name, "")) <= most for holder, name, most in identifiers)


class Reaction:
    """The reaction to one external event (see the module)."""

    def __init__(self, program: Program, kinds: Kinds, state: State, trigger: Event) -> None:
        """React to ``trigger``, the last event of the history, which ``state`` holds."""
        self.program = program
        """The manifests of the run."""
        self.kinds = kinds
        """The step kinds."""
        self.state = state
        """The current state: the history and the events of the commands emitted so far."""
        self.commands: list[Command] = []
        """The commands emitted so far."""
        self._cause = trigger.sequence
        self._last = trigger.sequence
        self._queue: deque[Event] = deque([trigger])
        self._entered: defaultdict[tuple[str, str], itertools.count[int]] = defaultdict(
            itertools.count
        )

    def next_event(self) -> Event | None:
        """Return the next event to react to, the cause of what is emitted from now on.

        The scope instance that the event ends, if it is running, ends now.

        ``None`` when the queue is empty or the run has ended (``I-REACT-4``).
        """
        if not self._queue or self.state.ended:
            return None
        event = self._queue.popleft()
        self.state.react_to(event.sequence)
        self._cause = event.sequence
        return event

    def emit(self, command: Command) -> None:
        """Emit ``command``: record its event in the state and queue it."""
        if not _within_bounds(command):
            raise Stopped("limit-exceeded")
        self._last += 1
        emitted = caused(command, self._cause)
        event = recorded(emitted, self._last)
        self.commands.append(emitted)
        self.state.apply(event)
        self._queue.append(event)

    def count_entry(self, scope: str, step: str) -> None:
        """Count an entry of ``step`` in ``scope``; stop the call at the one beyond the limit."""
        if next(self._entered[scope, step]) >= ENTRIES:
            raise Stopped("loop-limit-exceeded")

    def cancel_timers(self, activation: Activation) -> None:
        """Cancel every running timer of ``activation``, in the order they were started."""
        for timer in tuple(activation.timers):
            self.emit(cancel_timer(timer))
