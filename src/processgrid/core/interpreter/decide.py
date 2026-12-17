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
    EventRunStarted,
    RunError,
    is_external,
)
from processgrid.core.interpreter.manifests import Manifests
from processgrid.core.interpreter.reaction import Reaction, Stopped
from processgrid.core.interpreter.registry import Kinds, Unbuilt, UnbuiltError, discover
from processgrid.core.interpreter.start import initial_state, run_started
from processgrid.core.interpreter.state import State
from processgrid.core.interpreter.suspension import cancel_within

_discovered = functools.cache(discover)
"""The step kinds of this engine, found once: they are code, not input."""

_PENDING = frozenset(
    {
        "run.cancel-requested",
        "step.completed",
        "step.failed",
        "timer.fired",
        "signal.received",
        "human-task.answered",
        "agent.model-call-completed",
        "agent.model-call-failed",
        "agent.tool-call-completed",
        "agent.tool-call-failed",
        "agent.guardrail-completed",
        "agent.guardrail-failed",
        "agent.approval-granted",
        "agent.approval-denied",
        "subprocess.completed",
        "subprocess.failed",
    }
)
"""The events whose rules are not implemented yet."""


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
    refused with ``ValueError``.
    """
    if not history or not is_external(history[-1]):
        return ()
    started = history[0]
    if not isinstance(started, EventRunStarted):
        raise ValueError(f"a history begins with run.started, not with {started.type}")
    program = manifests.program(started)
    initial = initial_state(program, started)
    state = State(started, program.steps, ABSENT if isinstance(initial, RunError) else initial)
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
        case _ if event.type in _PENDING:
            raise UnbuiltError(f"the reaction to {event.type}")
        case _:
            # No rule reacts to any other event.
            pass
