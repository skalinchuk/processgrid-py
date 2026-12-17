"""The commands of the interpreter as typed values, one function to make each.

A command is the model generated from the specification's schema of its type. The functions here
make them, with one parameter for each member; a member that is left out is ``ABSENT``, so that a
payload can be ``null``. A command is made without its cause (``NO_CAUSE``): the reaction that
emits it gives it the event it reacts to (``Reaction.emit``).

``recorded`` gives the event that applying a command records (``C-APPLY-2``), ``command_json`` the
command as JSON data.
"""

from collections.abc import Iterable
from typing import Literal

from pydantic import TypeAdapter

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.interpreter.events import (
    UNKNOWN,
    Event,
    RunError,
    RunGuardrail,
    RunPin,
    model_json,
    read_event,
)
from processgrid.core.model import _generated as model

NO_CAUSE = 0
"""The cause of a command that is not emitted yet: no event has the sequence 0."""

EVENT_OF = {
    "schedule-step": "step.scheduled",
    "complete-step": "step.completed",
    "fail-step": "step.failed",
    "schedule-retry": "step.retry-scheduled",
    "cancel-step": "step.cancelled",
    "start-timer": "timer.started",
    "cancel-timer": "timer.cancelled",
    "call-model": "agent.model-call-requested",
    "call-tool": "agent.tool-call-requested",
    "reject-tool-call": "agent.tool-call-failed",
    "request-approval": "agent.approval-requested",
    "call-guardrail": "agent.guardrail-requested",
    "start-map": "map.started",
    "join-map": "map.joined",
    "start-parallel": "parallel.started",
    "join-parallel": "parallel.joined",
    "start-subprocess": "subprocess.started",
    "cancel-subprocess": "subprocess.cancel-requested",
    "create-human-task": "human-task.created",
    "mark-human-task-overdue": "human-task.overdue",
    "escalate-human-task": "human-task.escalated",
    "time-out-human-task": "human-task.timed-out",
    "cancel-human-task": "human-task.cancelled",
    "complete-run": "run.completed",
    "fail-run": "run.failed",
    "cancel-run": "run.cancelled",
}
"""The type of the event that each type of command records."""

_FIRE_AT = frozenset({"start-timer", "schedule-retry"})
"""The commands whose event has a ``fireAt`` that the engine fills in."""

type Command = model.Command
"""A command of any type."""

type CancelReason = Literal["run-cancelled", "join", "timeout"]
"""Why an activation is cancelled."""

# A type alias is a type form at run time; the checkers see it as a value.
_COMMAND: TypeAdapter[Command] = TypeAdapter(Command)


def _command(command: str, /, **members: object) -> Command:
    """Return the command of type ``command`` with the ``members`` that are not ``ABSENT``."""
    present = {name: value for name, value in members.items() if value is not ABSENT}
    return _COMMAND.validate_python({"type": command, "cause": NO_CAUSE, **present})


def read_command(data: JsonObject) -> Command:
    """Return the command that ``data``, valid against the schema of commands, holds."""
    return _COMMAND.validate_python(data)


def command_json(command: Command) -> JsonObject:
    """Return ``command`` as JSON data."""
    return model_json(command)


def caused(command: Command, cause: int) -> Command:
    """Return ``command`` with the sequence ``cause`` of the event it reacts to."""
    return command.model_copy(update={"cause": cause})


def recorded(command: Command, sequence: int) -> Event:
    """Return the event that applying ``command`` records, with the ``sequence`` it receives.

    What the engine fills in, its ``time`` and ``fireAt``, is ``UNKNOWN``.
    """
    members = command_json(command)
    members.update(type=EVENT_OF[command.type], sequence=sequence, time=UNKNOWN)
    if command.type in _FIRE_AT:
        members["fireAt"] = UNKNOWN
    if command.type == "start-subprocess":
        # The child run records its input itself.
        del members["input"]
    return read_event(members)


# --- Steps ---------------------------------------------------------------------------------------


def schedule_step(  # noqa: PLR0913 - one parameter for each member
    activation: str,
    kind: str,
    *,
    attempt: int = 1,
    uses: RunPin | Absent = ABSENT,
    input: JsonValue | Absent = ABSENT,  # noqa: A002 - the name of the member
    key: str | Absent = ABSENT,
) -> Command:
    """Begin an attempt; with ``key``, its idempotency key, also deliver the invocation."""
    invocation = ABSENT if key is ABSENT else {"idempotencyKey": key}
    return _command(
        "schedule-step",
        activation=activation,
        attempt=attempt,
        kind=kind,
        uses=uses,
        input=input,
        invocation=invocation,
    )


def complete_step(  # noqa: PLR0913 - one parameter for each member
    activation: str,
    *,
    attempt: int = 1,
    output: JsonValue | Absent = ABSENT,
    state: JsonValue | Absent = ABSENT,
    next: str | Absent = ABSENT,  # noqa: A002 - the name of the member
    signal: int | Absent = ABSENT,
) -> Command:
    """Complete an activation."""
    return _command(
        "complete-step",
        activation=activation,
        attempt=attempt,
        output=output,
        state=state,
        next=next,
        signal=signal,
    )


def fail_step(activation: str, error: RunError, *, attempt: int = 1) -> Command:
    """Fail an attempt of an activation."""
    return _command("fail-step", activation=activation, attempt=attempt, error=error)


def schedule_retry(
    activation: str, attempt: int, *, delay: int, timer: str, turn: int | Absent = ABSENT
) -> Command:
    """Make ``attempt`` after ``delay`` milliseconds; with ``turn``, of the model call of a turn."""
    return _command(
        "schedule-retry",
        activation=activation,
        attempt=attempt,
        turn=turn,
        delay=delay,
        timer=timer,
    )


def cancel_step(activation: str, reason: CancelReason) -> Command:
    """End an activation as cancelled."""
    return _command("cancel-step", activation=activation, reason=reason)


# --- Timers --------------------------------------------------------------------------------------


def start_timer(timer: str, *, duration: int) -> Command:
    """Start a timer for a length of time in milliseconds."""
    return _command("start-timer", timer=timer, duration=duration)


def start_timer_at(timer: str, *, at: str) -> Command:
    """Start a timer for an instant, an RFC 3339 date-time in UTC with the suffix ``Z``."""
    return _command("start-timer", timer=timer, at=at)


def cancel_timer(timer: str) -> Command:
    """Cancel a timer that has not fired."""
    return _command("cancel-timer", timer=timer)


# --- Agents --------------------------------------------------------------------------------------


def call_model(activation: str, *, turn: int, attempt: int, key: str) -> Command:
    """Send the conversation so far to the model."""
    return _command(
        "call-model", activation=activation, turn=turn, attempt=attempt, idempotencyKey=key
    )


def call_tool(  # noqa: PLR0913 - one parameter for each member
    activation: str, *, turn: int, index: int, skill: RunPin, arguments: JsonValue, key: str
) -> Command:
    """Deliver the invocation of a skill that the model asked for."""
    return _command(
        "call-tool",
        activation=activation,
        turn=turn,
        index=index,
        skill=skill,
        arguments=arguments,
        idempotencyKey=key,
    )


def reject_tool_call(activation: str, *, turn: int, index: int, error: RunError) -> Command:
    """Give the model ``error`` as the result of a tool call that is not made."""
    return _command("reject-tool-call", activation=activation, turn=turn, index=index, error=error)


def request_tool_approval(  # noqa: PLR0913 - one parameter for each member
    activation: str,
    *,
    turn: int,
    index: int,
    skill: RunPin,
    effects: Iterable[str],
    arguments: JsonValue,
) -> Command:
    """Ask a person to approve a tool call."""
    return _command(
        "request-approval",
        activation=activation,
        turn=turn,
        index=index,
        skill=skill,
        effects=tuple(effects),
        arguments=arguments,
    )


def request_guardrail_approval(
    activation: str,
    *,
    guardrail: RunGuardrail,
    skill: RunPin,
    effects: Iterable[str],
    arguments: JsonValue,
) -> Command:
    """Ask a person to approve the call of a guardrail."""
    return _command(
        "request-approval",
        activation=activation,
        guardrail=guardrail,
        skill=skill,
        effects=tuple(effects),
        arguments=arguments,
    )


def call_guardrail(
    activation: str, *, guardrail: RunGuardrail, skill: RunPin, value: JsonValue, key: str
) -> Command:
    """Deliver the invocation of the skill of a guardrail with the value it checks."""
    return _command(
        "call-guardrail",
        activation=activation,
        guardrail=guardrail,
        skill=skill,
        value=value,
        idempotencyKey=key,
    )


# --- Maps and branches ---------------------------------------------------------------------------


def start_map(
    activation: str, items: Iterable[JsonValue], *, concurrency: int | Absent = ABSENT
) -> Command:
    """Record the fan-out of a map step; without ``concurrency`` it is unbounded."""
    return _command("start-map", activation=activation, items=tuple(items), concurrency=concurrency)


def join_map(activation: str, *, completed: int, failed: int, cancelled: int) -> Command:
    """Record the join of a map step."""
    return _command(
        "join-map", activation=activation, completed=completed, failed=failed, cancelled=cancelled
    )


def start_parallel(activation: str, branches: Iterable[str]) -> Command:
    """Record the fan-out of a parallel step."""
    return _command("start-parallel", activation=activation, branches=tuple(branches))


def join_parallel(
    activation: str,
    join: Literal["all", "first"],
    *,
    completed: Iterable[str],
    failed: Iterable[str],
    cancelled: Iterable[str],
) -> Command:
    """Record the join of a parallel step."""
    return _command(
        "join-parallel",
        activation=activation,
        join=join,
        completed=tuple(completed),
        failed=tuple(failed),
        cancelled=tuple(cancelled),
    )


# --- Child runs ----------------------------------------------------------------------------------


def start_subprocess(  # noqa: PLR0913 - one parameter for each member
    activation: str,
    *,
    process: RunPin,
    mode: Literal["sync", "detached"],
    run: str,
    input: JsonValue,  # noqa: A002 - the name of the member
    attempt: int = 1,
) -> Command:
    """Create the child run ``run``."""
    return _command(
        "start-subprocess",
        activation=activation,
        attempt=attempt,
        process=process,
        mode=mode,
        runId=run,
        input=input,
    )


def cancel_subprocess(activation: str, *, attempt: int, run: str) -> Command:
    """Ask for the child run ``run`` to be cancelled."""
    return _command("cancel-subprocess", activation=activation, attempt=attempt, runId=run)


# --- Tasks ---------------------------------------------------------------------------------------


def create_human_task(
    activation: str,
    *,
    title: str,
    assignees: Iterable[str],
    instructions: str | Absent = ABSENT,
) -> Command:
    """Create a task for people."""
    return _command(
        "create-human-task",
        activation=activation,
        title=title,
        instructions=instructions,
        assignees=tuple(assignees),
    )


def mark_human_task_overdue(activation: str) -> Command:
    """Record that an open task passed its due time."""
    return _command("mark-human-task-overdue", activation=activation)


def escalate_human_task(activation: str, *, level: int, assignees: Iterable[str]) -> Command:
    """Give an open task to other assignees."""
    return _command(
        "escalate-human-task", activation=activation, level=level, assignees=tuple(assignees)
    )


def time_out_human_task(activation: str, *, level: int) -> Command:
    """Close an open task whose last timeout passed."""
    return _command("time-out-human-task", activation=activation, level=level)


def cancel_human_task(activation: str) -> Command:
    """Withdraw an open task."""
    return _command("cancel-human-task", activation=activation)


# --- The end of a run ----------------------------------------------------------------------------


def complete_run(output: JsonValue) -> Command:
    """End the run with an output."""
    return _command("complete-run", output=output)


def fail_run(error: RunError) -> Command:
    """End the run with an error."""
    return _command("fail-run", error=error)


def cancel_run(reason: str | Absent = ABSENT) -> Command:
    """End the run as cancelled."""
    return _command("cancel-run", reason=reason)
