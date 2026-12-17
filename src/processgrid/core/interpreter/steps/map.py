"""The ``map`` step: it runs its body once for each item of a list (``I-MAP``).

The scope instances of the items that were started are ``scopes`` of the activation, in the order of
the indexes, because items are started in that order. The state says of each whether it runs,
completed or failed; every other item is cancelled at the join, one never started included.
"""

from decimal import Decimal

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import (
    CancelReason,
    complete_step,
    fail_step,
    join_map,
    start_map,
)
from processgrid.core.interpreter.entry import begin, enter, fail_at_entry, start_timeout
from processgrid.core.interpreter.errors import expression_error
from processgrid.core.interpreter.events import RunError
from processgrid.core.interpreter.identifiers import item_scope
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.state import Activation, Scope
from processgrid.core.interpreter.suspension import cancel_within
from processgrid.core.interpreter.values import EvaluationError, evaluate
from processgrid.core.validator.graphs import Step
from processgrid.core.validator.values import member


class Map(StepKind):
    """The rules of ``map``."""

    name = "map"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Fan out: start the first items, as many as may run at once (``I-MAP-1``)."""
        activation = entry.activation
        items = evaluate(reaction.program, reaction.state, entry.step, entry.scope, "items")
        if isinstance(items, EvaluationError):
            fail_at_entry(reaction, entry, expression_error(items))
            return
        # The value of the expression is a list (PGV021).
        assert isinstance(items, list)  # noqa: S101 - see above
        most = _concurrency(entry.step)
        begin(reaction, entry)
        if items:
            start_timeout(reaction, entry)
        reaction.emit(start_map(activation, items, concurrency=ABSENT if most is None else most))
        if not items:
            reaction.emit(join_map(activation, completed=0, failed=0, cancelled=0))
            reaction.emit(complete_step(activation, output=[]))
            return
        for index in range(len(items) if most is None else min(len(items), most)):
            _start(reaction, activation, entry.step, index)

    def scope_completed(self, reaction: Reaction, activation: Activation, scope: Scope) -> None:
        """Start the next item and, when every item has completed, join (``I-MAP-3``)."""
        del scope
        started = len(activation.scopes)
        if started < len(activation.items):
            _start(reaction, activation.id, activation.step, started)
        # Items mostly end in their order, so an item that still runs is found first from the end.
        elif all(item.status == "completed" for item in reversed(activation.scopes)):
            _join(reaction, activation)
            # An item completes with an output (I-END-1).
            outputs = [item.output for item in activation.scopes if item.output is not ABSENT]
            reaction.emit(complete_step(activation.id, output=outputs))

    def scope_failed(
        self, reaction: Reaction, activation: Activation, scope: Scope, error: RunError
    ) -> None:
        """Cancel the other items and fail with the failure of the item (``I-MAP-4``)."""
        del scope
        _stop(reaction, activation, "join")
        reaction.emit(fail_step(activation.id, error))

    def timed_out(self, reaction: Reaction, activation: Activation) -> None:
        """Cancel the items that run (``I-MAP-6``); the step has no other timer than this one."""
        _stop(reaction, activation, "timeout")


def _concurrency(step: Step) -> int | None:
    """Return how many items may run at once, ``None`` for all of them."""
    written = step.value["concurrency"]
    # A whole number in a manifest valid under its schema, also when it is written as 3.0.
    return int(written) if isinstance(written, int | Decimal) else None


def _start(reaction: Reaction, activation: str, step: Step, index: int) -> None:
    """Enter the start step of the body for the item ``index`` (``I-MAP-2``)."""
    scope = reaction.state.scope(item_scope(activation, index))
    enter(reaction, str(member(step.value, "body")["start"]), scope)


def _stop(reaction: Reaction, activation: Activation, reason: CancelReason) -> None:
    """Cancel every active activation of the items, and join."""
    cancel_within(reaction, activation, reason)
    _join(reaction, activation)


def _join(reaction: Reaction, activation: Activation) -> None:
    """Record the join; the items that neither completed nor failed are cancelled (``I-MAP-7``)."""
    ends = [item.status for item in activation.scopes]
    completed, failed = ends.count("completed"), ends.count("failed")
    cancelled = len(activation.items) - completed - failed
    reaction.emit(join_map(activation.id, completed=completed, failed=failed, cancelled=cancelled))
