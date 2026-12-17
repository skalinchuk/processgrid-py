"""The start of a run (``I-RUN-4``, ``I-RUN-5``).

Resolving the references of a run, and validating its input, is done by the engine before the run
is created (``I-RUN-1``); the pins it records are read by ``manifests``.
"""

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.interpreter.commands import fail_run
from processgrid.core.interpreter.entry import enter
from processgrid.core.interpreter.errors import core_error, expression_error
from processgrid.core.interpreter.events import EventRunStarted, RunError
from processgrid.core.interpreter.manifests import Program
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.values import EvaluationError, evaluate_initial_state


def initial_state(program: Program, started: EventRunStarted) -> JsonValue | Absent | RunError:
    """Return the initial state of the run, or the error that computing it gives (``I-RUN-5``).

    ``ABSENT`` for a process without a state type.
    """
    value = evaluate_initial_state(program, started)
    if isinstance(value, EvaluationError):
        return expression_error(value)
    if value is not ABSENT and not program.admits_state(value):
        return core_error("state-invalid")
    return value


def run_started(reaction: Reaction) -> None:
    """Enter the start step of the process, or fail the run (``I-RUN-4``)."""
    initial = initial_state(reaction.program, reaction.state.started)
    if isinstance(initial, RunError):
        reaction.emit(fail_run(initial))
    else:
        enter(reaction, reaction.program.start, reaction.state.root)
