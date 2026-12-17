"""The ``wait`` step: a length of time, an instant, a signal or a condition (``I-WAIT``).

The timeout of the step is shared with every other kind, and cancels the timer of the wait
(``I-WAIT-9``) as the default of ``StepKind.timed_out`` does.
"""

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import (
    Command,
    complete_step,
    fail_step,
    start_timer,
    start_timer_at,
)
from processgrid.core.interpreter.entry import begin, fail_at_entry, start_timeout
from processgrid.core.interpreter.errors import expression_error
from processgrid.core.interpreter.events import EventSignalReceived, RunError, given
from processgrid.core.interpreter.identifiers import TimerName, wait_timer
from processgrid.core.interpreter.instants import in_utc
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.state import Activation, Scope
from processgrid.core.interpreter.values import EvaluationError, evaluate
from processgrid.core.validator.graphs import Step
from processgrid.core.validator.rules.processes import milliseconds
from processgrid.core.validator.values import member

OUT_OF_RANGE = EvaluationError("PGX308")
"""The error of an instant that no date-time in UTC denotes: a timestamp out of range."""


def _payload(signal: EventSignalReceived) -> JsonValue:
    """Return the payload of ``signal``, the empty object when it has none."""
    payload = given(signal, "payload")
    return {} if payload is ABSENT else payload


def _available(reaction: Reaction, step: Step, signal: EventSignalReceived) -> bool:
    """Whether ``signal``, an effective one, is available to ``step`` (``I-WAIT-5``)."""
    until = member(step.value, "until")
    if signal.name != until.get("signal") or signal.sequence in reaction.state.consumed:
        return False
    at = f"{step.pointer}/until/payload"
    return "payload" not in until or reaction.program.admits_at(at, _payload(signal))


def _consume(activation: str, signal: EventSignalReceived) -> Command:
    """Complete ``activation`` with ``signal``, which no other wait ends with any more."""
    return complete_step(activation, output=_payload(signal), signal=signal.sequence)


def _holds(reaction: Reaction, step: Step, scope: Scope) -> bool | RunError:
    """Return the value of the condition of ``step`` with the current state, or its error."""
    found = evaluate(reaction.program, reaction.state, step, scope, "until", "condition")
    return expression_error(found) if isinstance(found, EvaluationError) else found is True


class Wait(StepKind):
    """The rules of ``wait``."""

    name = "wait"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Wait as ``until`` says, or end the step at once."""
        until = member(entry.step.value, "until")
        match until["type"]:
            case "duration":
                length = milliseconds(str(until["duration"]))
                timer = start_timer(wait_timer(entry.activation), duration=length)
                self._suspend(reaction, entry, timer)
            case "timestamp":
                self._enter_instant(reaction, entry)
            case "signal":
                self._enter_signal(reaction, entry)
            case _:
                self._enter_condition(reaction, entry)

    @staticmethod
    def _suspend(reaction: Reaction, entry: Entry, *timer: Command) -> None:
        begin(reaction, entry)
        start_timeout(reaction, entry)
        for command in timer:
            reaction.emit(command)

    def _enter_instant(self, reaction: Reaction, entry: Entry) -> None:
        """Start the timer of the instant, in UTC (``I-WAIT-2``)."""
        program, state, step, scope = reaction.program, reaction.state, entry.step, entry.scope
        found = evaluate(program, state, step, scope, "until", "timestamp")
        if not isinstance(found, EvaluationError):
            # Static validation admits a timestamp, or a string of the format date-time.
            at = in_utc(str(found))
            if at is not None:
                timer = start_timer_at(wait_timer(entry.activation), at=at)
                self._suspend(reaction, entry, timer)
                return
            found = OUT_OF_RANGE
        fail_at_entry(reaction, entry, expression_error(found))

    def _enter_signal(self, reaction: Reaction, entry: Entry) -> None:
        """Take the oldest signal that is available, or wait for one (``I-WAIT-4``)."""
        for signal in reaction.state.signals:
            if _available(reaction, entry.step, signal):
                begin(reaction, entry)
                reaction.emit(_consume(entry.activation, signal))
                return
        self._suspend(reaction, entry)

    def _enter_condition(self, reaction: Reaction, entry: Entry) -> None:
        """Complete when the condition holds already, or wait (``I-WAIT-7``)."""
        held = _holds(reaction, entry.step, entry.scope)
        if isinstance(held, RunError):
            fail_at_entry(reaction, entry, held)
        elif held:
            begin(reaction, entry)
            reaction.emit(complete_step(entry.activation, output={}))
        else:
            self._suspend(reaction, entry)

    def timer_fired(self, reaction: Reaction, activation: Activation, timer: TimerName) -> None:
        """Complete when the time has come (``I-WAIT-3``)."""
        del timer
        reaction.emit(complete_step(activation.id, output={}))

    def signal_received(self, reaction: Reaction, event: EventSignalReceived) -> None:
        """Complete the wait scheduled first that the signal is available to (``I-WAIT-6``)."""
        for waiting in reaction.state.active(self.name):
            if _available(reaction, waiting.step, event):
                reaction.emit(_consume(waiting.id, event))
                return

    def state_changed(self, reaction: Reaction) -> None:
        """Evaluate every condition that is waited for again (``I-WAIT-8``)."""
        for waiting in reaction.state.active(self.name):
            if "condition" not in member(waiting.step.value, "until"):
                continue
            held = _holds(reaction, waiting.step, waiting.scope)
            if isinstance(held, RunError):
                reaction.emit(fail_step(waiting.id, held))
            elif held:
                reaction.emit(complete_step(waiting.id, output={}))
