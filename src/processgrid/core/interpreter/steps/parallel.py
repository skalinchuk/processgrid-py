"""The ``parallel`` step: branches that run at once, and their join (``I-PARALLEL``).

A branch ends in the reaction to the event that ends it, so branches that reach their end in one
reaction join in the order of these events; one whose end is still in the queue at the join counts
as cancelled.
"""

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import (
    complete_step,
    fail_step,
    join_parallel,
    start_parallel,
)
from processgrid.core.interpreter.entry import begin, enter, start_timeout
from processgrid.core.interpreter.events import RunError
from processgrid.core.interpreter.identifiers import branch_scope
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.state import Activation, Scope, Status
from processgrid.core.interpreter.suspension import cancel_within
from processgrid.core.validator.values import member

FIRST = "first"
"""The join that the first branch to complete decides; the other is ``all``, the default."""


def _ended(activation: Activation, status: Status) -> list[str]:
    """Return the branches that ended with ``status``, in the order of their names."""
    return sorted(str(scope.branch) for scope in activation.scopes if scope.status == status)


def _output(scope: Scope) -> JsonValue:
    """Return the output of a branch that completed."""
    # An end step completes with an output (I-END-1).
    assert scope.output is not ABSENT  # noqa: S101 - see above
    return scope.output


def _is_first(activation: Activation) -> bool:
    return activation.step.value.get("join") == FIRST


def _join(reaction: Reaction, activation: Activation) -> None:
    """Record how each branch ended (``I-PARALLEL-4``)."""
    completed, failed = _ended(activation, "completed"), _ended(activation, "failed")
    ended = {*completed, *failed}
    reaction.emit(
        join_parallel(
            activation.id,
            "first" if _is_first(activation) else "all",
            completed=completed,
            failed=failed,
            # The branches are in the order of their names since the fan-out.
            cancelled=[branch for branch in activation.branches if branch not in ended],
        )
    )


class Parallel(StepKind):
    """The rules of ``parallel``."""

    name = "parallel"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Fan out and enter the first step of every branch (``I-PARALLEL-1``)."""
        branches = member(entry.step.value, "branches")
        names = sorted(branches)
        begin(reaction, entry)
        start_timeout(reaction, entry)
        reaction.emit(start_parallel(entry.activation, names))
        for name in names:
            scope = reaction.state.scope(branch_scope(entry.activation, name))
            enter(reaction, str(member(branches, name)["start"]), scope)

    def scope_completed(self, reaction: Reaction, activation: Activation, scope: Scope) -> None:
        """Join at the first completion, or at that of the last branch (``I-PARALLEL-2``)."""
        output: JsonObject
        if _is_first(activation):
            cancel_within(reaction, activation, "join")
            output = {"branch": scope.branch, "output": _output(scope)}
        elif len(_ended(activation, "completed")) == len(activation.branches):
            output = {str(each.branch): _output(each) for each in activation.scopes}
        else:
            return
        _join(reaction, activation)
        reaction.emit(complete_step(activation.id, output=output))

    def scope_failed(
        self, reaction: Reaction, activation: Activation, scope: Scope, error: RunError
    ) -> None:
        """Join at the first failure, or at that of the last branch (``I-PARALLEL-3``)."""
        del scope
        if not _is_first(activation):
            cancel_within(reaction, activation, "join")
        elif len(_ended(activation, "failed")) < len(activation.branches):
            return
        _join(reaction, activation)
        reaction.emit(fail_step(activation.id, error))

    def timed_out(self, reaction: Reaction, activation: Activation) -> None:
        """Cancel every branch that still runs, and join (``I-PARALLEL-5``)."""
        cancel_within(reaction, activation, "timeout")
        _join(reaction, activation)
