"""The events of a history as typed values.

An event is the model generated from the specification's schema of its type: frozen, with its
members by name, and with every number exact. ``read_history`` reads the JSON data of a history,
which must be valid against ``event.schema.json`` (``I-DECIDE-6``); ``event_json`` writes an event
back. An optional payload that is absent and one that is ``null`` are both ``None`` as a member:
``given`` tells them apart.

The event that a command will record is an event too, with what the engine fills in not yet known
(``UNKNOWN``); see ``processgrid.core.interpreter.commands.recorded``. No rule reads the ``time`` or
the ``fireAt`` of an event (``I-DECIDE-3``).
"""

from collections.abc import Iterable
from typing import cast

from pydantic import BaseModel, Field, TypeAdapter

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.model._generated import (
    Event,
    EventAgentApprovalDenied,
    EventAgentApprovalGranted,
    EventAgentApprovalRequested,
    EventAgentGuardrailCompleted,
    EventAgentGuardrailFailed,
    EventAgentGuardrailRequested,
    EventAgentModelCallCompleted,
    EventAgentModelCallFailed,
    EventAgentModelCallRequested,
    EventAgentToolCallCompleted,
    EventAgentToolCallFailed,
    EventAgentToolCallRequested,
    EventHumanTaskAnswered,
    EventHumanTaskCancelled,
    EventHumanTaskCreated,
    EventHumanTaskTimedOut,
    EventMapStarted,
    EventParallelStarted,
    EventRunCancelled,
    EventRunCancelRequested,
    EventRunCompleted,
    EventRunFailed,
    EventRunStarted,
    EventSignalReceived,
    EventStepCancelled,
    EventStepCompleted,
    EventStepFailed,
    EventStepRetryScheduled,
    EventStepScheduled,
    EventSubprocessCancelRequested,
    EventSubprocessCompleted,
    EventSubprocessFailed,
    EventSubprocessStarted,
    EventTimerCancelled,
    EventTimerFired,
    EventTimerStarted,
    RunError,
    RunGuardrail,
    RunPin,
    RunProcessPin,
    RunResolution,
)
from processgrid.core.model.base import ClosedModel

UNKNOWN = ""
"""What the engine fills in, in the event of a command that is not applied yet."""

# A type alias is a type form at run time; the checkers see it as a value.
_EVENT: TypeAdapter[Event] = TypeAdapter(Event)


class RunShadow(ClosedModel):
    """The ``shadow`` of ``run.started``: the live run a shadow run was started beside."""

    run_id: str = Field(alias="runId")
    """The member ``runId``: the run started through the channel whose input the shadow run has."""


class ShadowRunStarted(EventRunStarted):
    """``run.started`` of a shadow run (``H-ROLL-12``), with its member ``shadow``.

    The member is not in the models generated from the pinned release of the specification; a
    history that has it is read with this model, and every other ``run.started`` with the generated
    one, so that nothing else changes.
    """

    shadow: RunShadow
    """The member ``shadow``."""


def read_event(data: JsonObject) -> Event:
    """Return the event that ``data``, valid against the schema of events, holds."""
    if data.get("type") == "run.started" and "shadow" in data:
        return ShadowRunStarted.model_validate(data)
    return _EVENT.validate_python(data)


def shadow_of(started: EventRunStarted) -> RunShadow | None:
    """Return the ``shadow`` of ``run.started``: ``None`` for a run that is not a shadow run."""
    return started.shadow if isinstance(started, ShadowRunStarted) else None


def read_history(history: Iterable[JsonObject]) -> tuple[Event, ...]:
    """Return the events of ``history``, oldest first."""
    return tuple(map(read_event, history))


def _plain(value: object) -> JsonValue:
    """Return the data of a dumped model as JSON data, every number kept as it is."""
    # The models hold JSON data only, and a dump has a tuple for an array of fixed members.
    if isinstance(value, dict):
        members = cast("dict[str, object]", value)  # pragma: no mutate - for the checkers only
        return {name: _plain(item) for name, item in members.items()}
    if isinstance(value, list | tuple):
        items = cast("list[object]", value)  # pragma: no mutate - for the checkers only
        return [_plain(item) for item in items]
    return cast("JsonValue", value)  # pragma: no mutate - for the checkers only


def model_json(model: BaseModel) -> JsonObject:
    """Return ``model`` as a JSON object with the members it was given, and no others."""
    dumped = model.model_dump(by_alias=True, exclude_unset=True)
    return {name: _plain(item) for name, item in dumped.items()}


def event_json(event: Event) -> JsonObject:
    """Return ``event`` as JSON data."""
    return model_json(event)


def given(model: BaseModel, member: str) -> JsonValue | Absent:
    """Return the payload ``member`` of ``model``, ``ABSENT`` when the model does not have it."""
    if member not in model.model_fields_set:
        return ABSENT
    found: JsonValue = getattr(model, member)
    return found


def cause_of(event: Event) -> int | None:
    """Return the sequence of the event whose reaction recorded ``event``, ``None`` for no such."""
    cause: int | None = getattr(event, "cause", None)
    return cause


def is_external(event: Event) -> bool:
    """Whether ``event`` came from outside: an event that a command recorded has a ``cause``."""
    return cause_of(event) is None


__all__ = [
    "UNKNOWN",
    "Event",
    "EventAgentApprovalDenied",
    "EventAgentApprovalGranted",
    "EventAgentApprovalRequested",
    "EventAgentGuardrailCompleted",
    "EventAgentGuardrailFailed",
    "EventAgentGuardrailRequested",
    "EventAgentModelCallCompleted",
    "EventAgentModelCallFailed",
    "EventAgentModelCallRequested",
    "EventAgentToolCallCompleted",
    "EventAgentToolCallFailed",
    "EventAgentToolCallRequested",
    "EventHumanTaskAnswered",
    "EventHumanTaskCancelled",
    "EventHumanTaskCreated",
    "EventHumanTaskTimedOut",
    "EventMapStarted",
    "EventParallelStarted",
    "EventRunCancelRequested",
    "EventRunCancelled",
    "EventRunCompleted",
    "EventRunFailed",
    "EventRunStarted",
    "EventSignalReceived",
    "EventStepCancelled",
    "EventStepCompleted",
    "EventStepFailed",
    "EventStepRetryScheduled",
    "EventStepScheduled",
    "EventSubprocessCancelRequested",
    "EventSubprocessCompleted",
    "EventSubprocessFailed",
    "EventSubprocessStarted",
    "EventTimerCancelled",
    "EventTimerFired",
    "EventTimerStarted",
    "RunError",
    "RunGuardrail",
    "RunPin",
    "RunProcessPin",
    "RunResolution",
    "RunShadow",
    "ShadowRunStarted",
    "cause_of",
    "event_json",
    "given",
    "is_external",
    "model_json",
    "read_event",
    "read_history",
    "shadow_of",
]
