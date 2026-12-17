"""Where a run goes when a step ends (``I-ROUTE``, ``I-ERROR``, ``I-END-3``, ``I-END-4``).

A completion leads to the next step, a failure to another attempt, to the step that ``onError``
names or to the end of the scope instance; the end of an ``end`` step is the end of its scope
instance either way.

None of that happens when the scope instance was cancelled while the event was in the queue: nothing
is entered, retried or ended there, and only the timers of the activation that still run are
cancelled. An enclosing scope instance needs no look of its own, since whatever ends it cancels the
scope instances inside it (``state``).
"""

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.entry import enter
from processgrid.core.interpreter.errors import typed_failure
from processgrid.core.interpreter.events import EventStepCompleted, EventStepFailed, given
from processgrid.core.interpreter.final import scope_completed, scope_failed
from processgrid.core.interpreter.policy import handler
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.retry import schedule_next_attempt
from processgrid.core.interpreter.state import END

WAIT = "wait"
"""The kind of the steps that a new state of the run can complete (``I-WAIT-8``)."""


def step_completed(reaction: Reaction, event: EventStepCompleted) -> None:
    """Enter the target of a step that completed, or end its scope instance.

    A new state of the run is shown to the waits also when the scope instance was cancelled.
    """
    activation = reaction.state.activations[event.activation]
    scope = activation.scope
    reaction.cancel_timers(activation)
    if scope.status == "cancelled":
        pass
    elif activation.kind == END:
        scope_completed(reaction, scope)
    else:
        # The event has a target for a branch step, which has no next of its own.
        target = event.next if event.next is not None else str(activation.step.value["next"])
        enter(reaction, target, scope)
    if given(event, "state") is not ABSENT and reaction.state.active(WAIT):
        reaction.kinds.of(WAIT).state_changed(reaction)


def step_failed(reaction: Reaction, event: EventStepFailed) -> None:
    """Retry an attempt that failed or, when its failure is final, handle it (``I-ERROR-1``)."""
    state = reaction.state
    activation = state.activations[event.activation]
    step, scope = activation.step, activation.scope
    if scope.status == "cancelled":
        reaction.cancel_timers(activation)
        return
    if activation.active:
        # The state has decided that the failure is retried (I-RETRY-2).
        schedule_next_attempt(reaction, activation)
        return
    reaction.cancel_timers(activation)
    target = handler(step)
    if target is not None:
        enter(reaction, target, scope)
    elif "onError" in step.value:
        scope_failed(
            reaction, scope, typed_failure(reaction.program, state, step, scope, "onError")
        )
    else:
        # An end step has no onError.
        scope_failed(reaction, scope, event.error)
