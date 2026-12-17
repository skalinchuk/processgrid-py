"""The ``subprocess`` step: it starts a child run and waits for it, or goes on (``I-SUB``).

The child run of an attempt is ``child`` of the activation in the state. A failed attempt is
retried, and its failure handled, by the shared rules; here a later attempt starts a child run of
its own. The engine gives a child run its pins, with ``Program.reached`` (``I-RUN-3``).
"""

from typing import Literal

from processgrid.core.interpreter.commands import (
    cancel_subprocess,
    complete_step,
    fail_step,
    start_subprocess,
)
from processgrid.core.interpreter.entry import begin, fail_at_entry, prepare, start_timeout
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import (
    Event,
    EventSubprocessCompleted,
    EventSubprocessFailed,
)
from processgrid.core.interpreter.identifiers import RUN_BOUND
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.state import Activation


class Subprocess(StepKind):
    """The rules of ``subprocess``."""

    name = "subprocess"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Start the child run of attempt 1; a detached step completes with it (``I-SUB-1``)."""
        prepared = prepare(reaction, entry)
        if prepared is None:
            return
        pin, given, child = prepared.uses, prepared.input, reaction.state.next_child
        if len(child) > RUN_BOUND:
            error = core_error("execution-failed")
            fail_at_entry(reaction, entry, error, uses=pin, input=given)
            return
        activation = entry.activation
        detached = entry.step.value.get("mode") == "detached"
        mode: Literal["sync", "detached"] = "detached" if detached else "sync"
        begin(reaction, entry, uses=pin, input=given)
        if not detached:
            start_timeout(reaction, entry)
        reaction.emit(start_subprocess(activation, process=pin, mode=mode, run=child, input=given))
        if detached:
            # Its retry and its timeout have nothing to act on (I-SUB-6).
            reaction.emit(complete_step(activation, output={"runId": child}))

    def retried(self, reaction: Reaction, activation: Activation) -> None:
        """Start a new child run with the input of the first attempt (``I-SUB-4``)."""
        first, child = activation.scheduled, reaction.state.next_child
        if len(child) > RUN_BOUND:
            error = core_error("execution-failed")
            reaction.emit(fail_step(activation.id, error, attempt=activation.attempt))
            return
        # The entry of the step has what it calls.
        assert first.uses is not None  # noqa: S101 - see above
        reaction.emit(
            start_subprocess(
                activation.id,
                attempt=activation.attempt,
                process=first.uses,
                mode="sync",
                run=child,
                input=first.input,
            )
        )

    def received(self, reaction: Reaction, activation: Activation, event: Event) -> None:
        """End the attempt as its child run ended (``I-SUB-2``, ``I-SUB-3``)."""
        if isinstance(event, EventSubprocessFailed):
            reaction.emit(fail_step(activation.id, event.error, attempt=event.attempt))
            return
        # No other event is about a subprocess step.
        assert isinstance(event, EventSubprocessCompleted)  # noqa: S101 - see above
        reaction.emit(complete_step(activation.id, attempt=event.attempt, output=event.output))

    def timed_out(self, reaction: Reaction, activation: Activation) -> None:
        """Cancel the child run, or the timer of the retry the step waits for (``I-SUB-5``)."""
        child = activation.child
        if child is not None and child.running:
            reaction.emit(cancel_subprocess(activation.id, attempt=child.attempt, run=child.run))
        super().timed_out(reaction, activation)
