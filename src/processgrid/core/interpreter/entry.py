"""Entering a step (``I-ENTER``)."""

from processgrid.core.interpreter.identifiers import activation_in
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.state import Scope


def enter(reaction: Reaction, step: str, scope: Scope) -> None:
    """Enter ``step`` in ``scope``: form its activation and emit the entry of its kind.

    ``scope`` is the scope instance of an activation that just ended or, for the first step of an
    item or a branch, ``reaction.state.scope`` of its identifier. The entry that is one too many in
    this call stops it instead (``I-REACT-5``).
    """
    reaction.count_entry(scope.id, step)
    found = reaction.program.steps[step]
    activation = activation_in(scope.id, step, scope.visits.get(step, 0) + 1)
    reaction.kinds.of(found.kind).enter(reaction, Entry(activation, found, scope))
