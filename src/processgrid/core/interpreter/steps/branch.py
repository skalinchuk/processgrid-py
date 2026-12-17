"""The ``branch`` step: it goes to the step of the first case that holds (``I-BRANCH``).

The target is decided once, at the entry, and recorded in the ``next`` of the completion, by which
``processgrid.core.interpreter.routing`` goes on (``I-BRANCH-3``).
"""

from processgrid.core.interpreter.commands import complete_step
from processgrid.core.interpreter.entry import begin, fail_at_entry
from processgrid.core.interpreter.errors import expression_error
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.values import EvaluationError, evaluate
from processgrid.core.validator.graphs import as_object
from processgrid.core.validator.values import items


class Branch(StepKind):
    """The rules of ``branch``."""

    name = "branch"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Complete with the target (``I-BRANCH-1``), or fail at a condition (``I-BRANCH-2``)."""
        step = entry.step
        target = step.value["default"]
        for index, case in enumerate(items(step.value, "cases")):
            holds = evaluate(
                reaction.program, reaction.state, step, entry.scope, "cases", index, "when"
            )
            if isinstance(holds, EvaluationError):
                fail_at_entry(reaction, entry, expression_error(holds))
                return
            if holds is True:
                target = as_object(case)["next"]
                break
        begin(reaction, entry)
        reaction.emit(complete_step(entry.activation, next=str(target)))
