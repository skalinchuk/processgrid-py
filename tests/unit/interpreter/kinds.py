"""Small step kinds for the tests of the shared rules, each as much of its kind as they need.

They are registered for the tests alone, beside the kinds of the engine. What a kind does in full is
in the chapter of the kind, and none of these follows it beyond what its docstring says.
"""

from tests.unit.interpreter.runs import scripted

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter import Kinds, discover
from processgrid.core.interpreter.commands import (
    complete_step,
    fail_step,
    start_map,
    start_parallel,
    start_subprocess,
)
from processgrid.core.interpreter.entry import begin, enter, fail_at_entry, prepare, start_timeout
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import Event, EventSignalReceived, RunError
from processgrid.core.interpreter.identifiers import branch_scope, item_scope, step_key
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.state import Activation, Scope
from processgrid.core.interpreter.suspension import cancel_within
from processgrid.core.interpreter.values import EvaluationError, evaluate
from processgrid.core.validator.values import member


def _skill(reaction: Reaction, entry: Entry) -> None:
    prepared = prepare(reaction, entry)
    if prepared is not None:
        key = step_key(reaction.state.run, entry.activation)
        begin(reaction, entry, uses=prepared.uses, input=prepared.input, key=key)
        start_timeout(reaction, entry)


def _pause(reaction: Reaction, entry: Entry) -> None:
    begin(reaction, entry)
    start_timeout(reaction, entry)


def _signalled(reaction: Reaction, event: EventSignalReceived) -> None:
    first = reaction.state.active("wait")[0]
    reaction.emit(complete_step(first.id, output={}, signal=event.sequence))


def _changed(reaction: Reaction) -> None:
    for waiting in reaction.state.active("wait"):
        reaction.emit(complete_step(waiting.id, output={}))


def _assign(reaction: Reaction, entry: Entry) -> None:
    written = evaluate(reaction.program, reaction.state, entry.step, entry.scope, "assign")
    if written is ABSENT or isinstance(written, EvaluationError):
        fail_at_entry(reaction, entry, core_error("state-invalid"))
        return
    begin(reaction, entry)
    stateful = reaction.state.value is not ABSENT
    reaction.emit(complete_step(entry.activation, state=written if stateful else ABSENT))


def _choose(reaction: Reaction, entry: Entry) -> None:
    begin(reaction, entry)
    reaction.emit(complete_step(entry.activation, next=str(entry.step.value["default"])))


def _fan_out(reaction: Reaction, entry: Entry) -> None:
    begin(reaction, entry)
    start_timeout(reaction, entry)
    if entry.step.kind == "map":
        reaction.emit(start_map(entry.activation, [0, 1]))
        body = member(entry.step.value, "body")
        starts = {item_scope(entry.activation, index): body["start"] for index in (0, 1)}
    else:
        branches = member(entry.step.value, "branches")
        reaction.emit(start_parallel(entry.activation, sorted(branches)))
        starts = {
            branch_scope(entry.activation, name): member(branches, name)["start"]
            for name in sorted(branches)
        }
    for scope, start in starts.items():
        enter(reaction, str(start), reaction.state.scope(scope))


def _joined(reaction: Reaction, activation: Activation, scope: Scope) -> None:
    del scope
    if all(each.status == "completed" for each in activation.scopes):
        outputs = [each.output for each in activation.scopes if each.output is not ABSENT]
        reaction.emit(complete_step(activation.id, output=outputs))


def _broken(reaction: Reaction, activation: Activation, scope: Scope, error: RunError) -> None:
    del scope
    cancel_within(reaction, activation, "join")
    reaction.emit(fail_step(activation.id, error))


def _call(reaction: Reaction, entry: Entry) -> None:
    prepared = prepare(reaction, entry)
    if prepared is not None:
        begin(reaction, entry, uses=prepared.uses, input=prepared.input)
        start_timeout(reaction, entry)
        _start_child(reaction, reaction.state.activations[entry.activation])


def _start_child(reaction: Reaction, activation: Activation) -> None:
    first = activation.scheduled
    assert first.uses is not None
    reaction.emit(
        start_subprocess(
            activation.id,
            attempt=activation.attempt,
            process=first.uses,
            mode="sync",
            run=reaction.state.next_child,
            input=first.input,
        )
    )


def _returned(reaction: Reaction, activation: Activation, event: Event) -> None:
    error = getattr(event, "error", None)
    if isinstance(error, RunError):
        reaction.emit(fail_step(activation.id, error, attempt=activation.attempt))
    else:
        reaction.emit(complete_step(activation.id, output={}, attempt=activation.attempt))


KINDS: Kinds = discover().replacing(
    # A step with "uses" whose attempts are delivered by their schedule-step.
    scripted("skill", _skill),
    # A step that any signal, and any new state of the run, completes.
    scripted("wait", _pause, signal_received=_signalled, state_changed=_changed),
    # A step that replaces the state by what it assigns.
    scripted("set", _assign),
    # A step that goes to its default.
    scripted("branch", _choose),
    # Steps that run two items, or every branch, and join when all have completed.
    scripted("map", _fan_out, scope_completed=_joined, scope_failed=_broken),
    scripted("parallel", _fan_out, scope_completed=_joined, scope_failed=_broken),
    # A step that starts a child run for each attempt.
    scripted("subprocess", _call, retried=_start_child, received=_returned),
)
"""The step kinds of these tests, and those of the engine that they do not replace."""
