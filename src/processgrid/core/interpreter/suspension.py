"""Cancellation, and what a suspended run keeps (``I-CANCEL``, ``I-SUSPEND``).

Cancelling an activation is the same for every kind of step: its inner activations, its running
timers, its open task and its running child run are all in the state. A step kind has nothing to
add, and calls ``cancel_within`` when it ends the activations it holds.

A suspended run is its history and nothing else (``I-SUSPEND-1``): ``decide`` folds the state from
the history in every call and keeps no object of a call, so there is no code for a resumption
(``I-SUSPEND-2``).
"""

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import (
    CancelReason,
    cancel_human_task,
    cancel_run,
    cancel_step,
    cancel_subprocess,
)
from processgrid.core.interpreter.events import EventRunCancelRequested
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.state import Activation


def cancel(reaction: Reaction, activation: Activation, reason: CancelReason) -> None:
    """Cancel an active activation with all it holds (``I-CANCEL-1``)."""
    cancel_within(reaction, activation, reason)
    reaction.cancel_timers(activation)
    if activation.task_open:
        reaction.emit(cancel_human_task(activation.id))
    child = activation.child
    if child is not None and child.running:
        reaction.emit(cancel_subprocess(activation.id, attempt=child.attempt, run=child.run))
    reaction.emit(cancel_step(activation.id, reason))


def cancel_within(reaction: Reaction, activation: Activation | None, reason: CancelReason) -> None:
    """Cancel every active activation in the scope instances that ``activation`` holds.

    They are cancelled in the order of their first ``step.scheduled``. ``None`` stands for the
    run, which holds the root scope instance.
    """
    for inner in tuple(reaction.state.activations.values()):
        if inner.active and inner.scope.holder is activation:
            cancel(reaction, inner, reason)


def run_cancel_requested(reaction: Reaction, event: EventRunCancelRequested) -> None:
    """Cancel the run with everything it holds (``I-CANCEL-2``)."""
    cancel_within(reaction, None, "run-cancelled")
    reaction.emit(cancel_run(ABSENT if event.reason is None else event.reason))
