"""The timeout of a step, and the timers of a run (``I-TIMEOUT``, ``I-RETRY-4``)."""

from processgrid.core.interpreter.commands import fail_step
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import EventTimerFired
from processgrid.core.interpreter.identifiers import RETRY, TIMEOUT, parse_timer
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.retry import retry_due
from processgrid.core.interpreter.state import Activation


def timer_fired(reaction: Reaction, event: EventTimerFired) -> None:
    """Apply the rule for the purpose of a timer that fired.

    The timeout and the retries of a step are the same for every kind; any other timer, the retry
    of a model call included, is of the kind that started it.
    """
    timer = parse_timer(event.timer)
    activation = reaction.state.activations[timer.activation]
    if timer.purpose == TIMEOUT:
        step_timed_out(reaction, activation)
    elif timer.purpose == RETRY and timer.turn is None:
        retry_due(reaction, activation)
    else:
        reaction.kinds.of(activation.kind).timer_fired(reaction, activation, timer)


def step_timed_out(reaction: Reaction, activation: Activation) -> None:
    """Fail the current attempt of ``activation``, whose timeout passed (``I-TIMEOUT-2``)."""
    reaction.kinds.of(activation.kind).timed_out(reaction, activation)
    reaction.emit(fail_step(activation.id, core_error("timeout"), attempt=activation.attempt))
