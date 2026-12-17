"""Entering a step (``I-ENTER``), and what the entries of the step kinds share.

``enter`` is called for every target of a route, for the start step of the run, and by a map or
parallel step for the first step of an item or a branch. The other functions are for the ``enter``
of a step kind, which calls one of these sequences:

- ``begin``, then ``start_timeout`` when the kind has a step timeout, then the commands of its own;
- for a step with ``uses``, first ``prepare``; when it returns ``None``, the entry has failed and
  nothing is left to do;
- ``fail_at_entry`` when the step fails at once.
"""

from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.interpreter.commands import fail_step, schedule_step, start_timer
from processgrid.core.interpreter.errors import core_error, expression_error
from processgrid.core.interpreter.events import RunError, RunPin
from processgrid.core.interpreter.identifiers import activation_in, timeout_timer
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.state import Scope
from processgrid.core.interpreter.values import EvaluationError, evaluate
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.rules.processes import milliseconds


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


def begin(
    reaction: Reaction,
    entry: Entry,
    *,
    uses: RunPin | Absent = ABSENT,
    input: JsonValue | Absent = ABSENT,  # noqa: A002 - the name of the member
    key: str | Absent = ABSENT,
) -> None:
    """Emit the ``schedule-step`` of attempt 1, with which every entry begins (``I-ENTER-1``)."""
    reaction.emit(schedule_step(entry.activation, entry.step.kind, uses=uses, input=input, key=key))


def fail_at_entry(
    reaction: Reaction,
    entry: Entry,
    error: RunError,
    *,
    uses: RunPin | Absent = ABSENT,
    input: JsonValue | Absent = ABSENT,  # noqa: A002 - the name of the member
) -> None:
    """Emit the entry of a step that fails at once: ``schedule-step``, then ``fail-step``."""
    begin(reaction, entry, uses=uses, input=input)
    reaction.emit(fail_step(entry.activation, error))


def start_timeout(reaction: Reaction, entry: Entry) -> None:
    """Start the timer of the step's timeout, when it has one (``I-ENTER-3``).

    Called right after ``begin``, by the kinds that have a step timeout (``I-TIMEOUT-1``) and only
    by an entry that neither fails nor completes the step.
    """
    timeout = entry.step.value.get("timeout")
    if isinstance(timeout, str):
        timer = timeout_timer(entry.activation)
        reaction.emit(start_timer(timer, duration=milliseconds(timeout)))


@dataclass(frozen=True, slots=True)
class Prepared:
    """What a step calls, and the valid input it calls it with."""

    uses: RunPin
    """The pin, as ``schedule-step`` gives it."""
    manifest: Manifest
    """The skill, agent or process."""
    input: JsonValue


def prepare(reaction: Reaction, entry: Entry) -> Prepared | None:
    """Return what a step with ``uses`` calls and its input, or fail its entry (``I-ENTER-2``).

    Nothing is emitted when there is a result. ``None`` means that the input could not be evaluated
    or is not valid, and that the whole entry is emitted.
    """
    callee = reaction.program.callee(entry.step)
    value = evaluate(reaction.program, reaction.state, entry.step, entry.scope, "with")
    if isinstance(value, EvaluationError):
        fail_at_entry(reaction, entry, expression_error(value), uses=callee.pin)
        return None
    given = {} if value is ABSENT else value
    if not reaction.program.admits_input(callee.manifest, given):
        error = core_error("input-invalid")
        fail_at_entry(reaction, entry, error, uses=callee.pin, input=given)
        return None
    return Prepared(callee.pin, callee.manifest, given)
