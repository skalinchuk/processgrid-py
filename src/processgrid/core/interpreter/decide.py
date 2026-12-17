"""The function ``decide`` (``I-DECIDE``), and which rules an event triggers.

The reaction to the last event of the history takes the events of its queue one at a time and
applies to each the rules that "Which rules an event triggers" lists, in that order.
"""

import functools
from collections.abc import Sequence

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import Command, fail_run
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import (
    Event,
    EventAgentApprovalDenied,
    EventAgentApprovalGranted,
    EventAgentGuardrailCompleted,
    EventAgentGuardrailFailed,
    EventAgentModelCallCompleted,
    EventAgentModelCallFailed,
    EventAgentToolCallCompleted,
    EventAgentToolCallFailed,
    EventHumanTaskAnswered,
    EventRunCancelRequested,
    EventRunStarted,
    EventSignalReceived,
    EventStepCompleted,
    EventStepFailed,
    EventSubprocessCompleted,
    EventSubprocessFailed,
    EventTimerFired,
    RunError,
    is_external,
)
from processgrid.core.interpreter.manifests import Manifests
from processgrid.core.interpreter.reaction import Reaction, Stopped
from processgrid.core.interpreter.registry import Kinds, Unbuilt, UnbuiltError, discover
from processgrid.core.interpreter.routing import WAIT, step_completed, step_failed
from processgrid.core.interpreter.start import initial_state, run_started
from processgrid.core.interpreter.state import State
from processgrid.core.interpreter.suspension import cancel_within, run_cancel_requested
from processgrid.core.interpreter.timeouts import timer_fired

_discovered = functools.cache(discover)
"""The step kinds of this engine, found once: they are code, not input."""


def decide(
    manifests: Manifests, history: Sequence[Event], kinds: Kinds | None = None
) -> tuple[Command, ...] | Unbuilt:
    """Return the commands that follow the last event of ``history``, in the order to apply them.

    ``manifests`` are the process of the run and everything its pins name; ``history`` the events of
    the run, oldest first, in full. The answer is empty when the last event is one that a command
    recorded, or that no rule reacts to. It is ``Unbuilt``, and no command is known, when a step
    kind that the reaction needs has no module. ``kinds`` are the step kinds, by default those of
    ``processgrid.core.interpreter.steps``.

    A history that does not begin with ``run.started``, and manifests that lack a pinned one, are
    refused with ``ValueError``; so is, as ``UnusableManifestError``, a manifest that the reaction
    cannot use because it is not valid or because its types refer to a schema file.
    """
    if not history or not is_external(history[-1]):
        return ()
    started = history[0]
    if not isinstance(started, EventRunStarted):
        raise ValueError(f"a history begins with run.started, not with {started.type}")
    program = manifests.program(started)
    initial = initial_state(program, started)
    # A run whose initial state fails ends before any rule reads the state.
    value = ABSENT if isinstance(initial, RunError) else initial  # pragma: no mutate - see above
    state = State(started, program.steps, value)
    # The state holds run.started already, which is effective.
    if not [True, *map(state.apply, history[1:])][-1]:
        return ()
    reaction = Reaction(program, _discovered() if kinds is None else kinds, state, history[-1])
    try:
        _run(reaction)
    except UnbuiltError as missing:
        return missing.unbuilt
    return tuple(reaction.commands)


def _run(reaction: Reaction) -> None:
    """React to the events of the queue until it is empty or a limit stops the call."""
    try:
        while (event := reaction.next_event()) is not None:
            _react(reaction, event)
    except Stopped as stopped:
        # I-REACT-5: what was emitted stays, and nothing more is reacted to.
        cancel_within(reaction, None, "run-cancelled")
        reaction.emit(fail_run(core_error(stopped.limit)))


def _react(reaction: Reaction, event: Event) -> None:
    """Apply the rules that ``event`` triggers, in their order."""
    match event:
        case EventRunStarted():
            run_started(reaction)
        case EventRunCancelRequested():
            run_cancel_requested(reaction, event)
        case EventStepCompleted():
            step_completed(reaction, event)
        case EventStepFailed():
            step_failed(reaction, event)
        case EventTimerFired():
            timer_fired(reaction, event)
        case EventSignalReceived() if reaction.state.active(WAIT):
            reaction.kinds.of(WAIT).signal_received(reaction, event)
        case (
            EventHumanTaskAnswered()
            | EventAgentModelCallCompleted()
            | EventAgentModelCallFailed()
            | EventAgentToolCallCompleted()
            | EventAgentToolCallFailed()
            | EventAgentGuardrailCompleted()
            | EventAgentGuardrailFailed()
            | EventAgentApprovalGranted()
            | EventAgentApprovalDenied()
            | EventSubprocessCompleted()
            | EventSubprocessFailed()
        ) if is_external(event):
            # A tool call that the interpreter itself rejected, with a cause, triggers no rule.
            activation = reaction.state.activations[event.activation]
            reaction.kinds.of(activation.kind).received(reaction, activation, event)
        case _:  # pragma: no mutate - no rule reacts to any other event
            pass
