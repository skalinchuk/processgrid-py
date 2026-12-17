"""The end of a scope instance, and of the run (``I-SCOPE``, ``I-FINAL``).

The run ends with the root scope instance. The end of an item or a branch is a matter of the map or
parallel step that holds it. That step is active then: its end would have cancelled the scope
instance, and the rules of ``routing`` end only one that is running.
"""

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import complete_run, fail_run
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import RunError
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.state import Scope


def scope_completed(reaction: Reaction, scope: Scope) -> None:
    """Apply the rules for ``scope``, which completed with its output (``I-SCOPE-1``)."""
    holder = scope.holder
    if holder is not None:
        reaction.kinds.of(holder.kind).scope_completed(reaction, holder, scope)
        return
    output = scope.output
    # An end step completes with an output (I-END-1).
    assert output is not ABSENT  # noqa: S101 - see above
    program = reaction.program
    if program.admits_output(program.process, output):
        reaction.emit(complete_run(output))
    else:
        reaction.emit(fail_run(core_error("output-invalid")))


def scope_failed(reaction: Reaction, scope: Scope, error: RunError) -> None:
    """Apply the rules for ``scope``, which failed with ``error`` (``I-SCOPE-2``)."""
    holder = scope.holder
    if holder is None:
        reaction.emit(fail_run(error))
    else:
        reaction.kinds.of(holder.kind).scope_failed(reaction, holder, scope, error)
