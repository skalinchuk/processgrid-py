"""The attempts of a step after the first (``I-RETRY``).

Whether a failure is retried is in the state of the run (``I-RETRY-2``), which an activation that
is retried stays active in; ``policy.admits_retry`` is the part of it that the manifest decides.
``delay`` serves the attempts of a step and those of a model call of an agent step (``I-AGENT-5``).
"""

from decimal import Decimal
from fractions import Fraction

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import schedule_retry, schedule_step
from processgrid.core.interpreter.events import given
from processgrid.core.interpreter.identifiers import retry_timer
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.state import Activation
from processgrid.core.validator.graphs import Step
from processgrid.core.validator.rules.processes import milliseconds
from processgrid.core.validator.values import member


def delay(step: Step, attempt: int) -> int:
    """Return the delay after the failed ``attempt`` in milliseconds, exactly (``I-RETRY-3``).

    0 for a ``retry`` without a ``backoff``.
    """
    backoff = member(member(step.value, "retry"), "backoff")
    if not backoff:
        return 0
    multiplier = backoff.get("multiplier", 1)
    # A number of a manifest valid under its schema.
    assert isinstance(multiplier, int | Decimal)  # noqa: S101 - see above
    product = milliseconds(str(backoff["delay"])) * Fraction(multiplier) ** (attempt - 1)
    if "maxDelay" in backoff:
        product = min(product, Fraction(milliseconds(str(backoff["maxDelay"]))))
    return int(product)


def schedule_next_attempt(reaction: Reaction, activation: Activation) -> None:
    """Schedule the attempt after the current one, which failed (``I-RETRY-3``)."""
    following = activation.attempt + 1
    reaction.emit(
        schedule_retry(
            activation.id,
            following,
            delay=delay(activation.step, activation.attempt),
            timer=retry_timer(activation.id, following),
        )
    )


def retry_due(reaction: Reaction, activation: Activation) -> None:
    """Make the attempt after the current one, whose delay has passed (``I-RETRY-4``).

    It sends the input of the first attempt.
    """
    first = activation.scheduled
    invocation = first.invocation
    reaction.emit(
        schedule_step(
            activation.id,
            activation.kind,
            attempt=activation.attempt + 1,
            uses=ABSENT if first.uses is None else first.uses,
            input=given(first, "input"),
            key=ABSENT if invocation is None else invocation.idempotency_key,
        )
    )
    if invocation is None:
        # The schedule-step of a skill step delivers the attempt; other kinds do it themselves.
        reaction.kinds.of(activation.kind).retried(reaction, activation)
