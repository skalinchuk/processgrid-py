"""The ``set`` step: it assigns members of the state of the run by expressions (``I-SET``).

The new state takes effect with the ``step.completed`` that records it (``I-SET-3``), in
``processgrid.core.interpreter.state``.
"""

from processgrid.core.interpreter.commands import complete_step
from processgrid.core.interpreter.entry import begin, fail_at_entry
from processgrid.core.interpreter.errors import core_error, expression_error
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.values import EvaluationError, evaluate


class Set(StepKind):
    """The rules of ``set``."""

    name = "set"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Complete with the new state (``I-SET-1``), or fail and leave it (``I-SET-2``)."""
        program, state = reaction.program, reaction.state
        # The members are assigned in code-point order, and one whose value is absent is left out.
        assigned = evaluate(program, state, entry.step, entry.scope, "assign")
        if isinstance(assigned, EvaluationError):
            fail_at_entry(reaction, entry, expression_error(assigned))
            return
        # A set step has assignments, and the state of its process is an object with members.
        assert isinstance(assigned, dict)  # noqa: S101 - see above
        assert isinstance(state.value, dict)  # noqa: S101 - see above
        changed = {**state.value, **assigned}
        if not program.admits_state(changed):
            fail_at_entry(reaction, entry, core_error("state-invalid"))
            return
        begin(reaction, entry)
        reaction.emit(complete_step(entry.activation, state=changed))
