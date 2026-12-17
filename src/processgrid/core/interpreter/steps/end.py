"""The ``end`` step: it finishes its scope instance with an output or a typed failure (``I-END``).

What its completion and its failure do to the scope instance (``I-END-3``, ``I-END-4``) is shared
with every other end of a scope instance, in ``processgrid.core.interpreter.final``.
"""

from processgrid.core.interpreter.commands import complete_step
from processgrid.core.interpreter.entry import begin, fail_at_entry
from processgrid.core.interpreter.errors import expression_error, typed_failure
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.values import EvaluationError, evaluate


class End(StepKind):
    """The rules of ``end``."""

    name = "end"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Complete with the output (``I-END-1``), or fail with the failure (``I-END-2``)."""
        program, state, step, scope = reaction.program, reaction.state, entry.step, entry.scope
        if "fail" in step.value:
            fail_at_entry(reaction, entry, typed_failure(program, state, step, scope, "fail"))
            return
        output = evaluate(program, state, step, scope, "output")
        if isinstance(output, EvaluationError):
            fail_at_entry(reaction, entry, expression_error(output))
            return
        begin(reaction, entry)
        reaction.emit(complete_step(entry.activation, output=output))
