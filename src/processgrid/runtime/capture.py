"""Payload capture: what a copy of a history that leaves the engine shows (``E-RED-2`` and on)."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import Canonical, canonical
from processgrid.core.diagnostics import ABSENT, Absent, join
from processgrid.core.digests import file_digest

type Mode = Literal["full", "digest", "none"]
"""How much of a payload is kept."""

type _Place = tuple[str | int, ...]

_INPUTS = {
    "run.started": "input",
    "step.scheduled": "input",
    "agent.tool-call-requested": "arguments",
    "agent.approval-requested": "arguments",
    "agent.guardrail-requested": "value",
}
"""The payload member of each event that the mode of inputs applies to."""

_OUTPUTS = {
    "run.completed": "output",
    "step.completed": "output",
    "agent.model-call-completed": "output",
    "agent.tool-call-completed": "output",
    "agent.guardrail-completed": "verdict",
    "subprocess.completed": "output",
    "signal.received": "payload",
    "human-task.answered": "answer",
}
"""The payload member of each event that the mode of outputs applies to."""


@dataclass(frozen=True, slots=True)
class Capture:
    """The ``payloadCapture`` of an environment."""

    inputs: Mode = "full"
    outputs: Mode = "full"


def _places(event: JsonObject) -> Iterator[tuple[_Place, bool]]:
    """Yield every place where ``event`` may have a payload value, and whether it is an input."""
    kind = str(event["type"])
    if kind in _INPUTS:
        yield (_INPUTS[kind],), True
    if kind in _OUTPUTS:
        yield (_OUTPUTS[kind],), False
    yield ("state",), False
    yield ("trigger", "context"), True
    yield ("error", "payload"), False
    items, calls = event.get("items"), event.get("toolCalls")
    for index in range(len(items) if isinstance(items, list) else 0):
        yield ("items", index), True
    for index in range(len(calls) if isinstance(calls, list) else 0):
        yield ("toolCalls", index, "arguments"), False


def _record(value: JsonValue, mode: Mode) -> JsonObject:
    """Return the redaction record of ``value``."""
    form = canonical(value) if mode == "digest" else None
    if isinstance(form, Canonical):
        return {"capture": "digest", "digest": file_digest(form.data), "length": len(form.data)}
    # A number that canonical JSON cannot hold leaves no digest, so nothing is kept.
    return {"capture": "none"}


def _take(value: JsonValue, place: _Place) -> tuple[JsonValue, JsonValue | Absent]:
    """Return a copy of ``value`` with ``null`` at ``place``, and what was there if anything."""
    if not place:
        return None, value
    part, rest = place[0], place[1:]
    if isinstance(value, dict) and part in value:
        inner, taken = _take(value[str(part)], rest)
        return {**value, str(part): inner}, taken
    if isinstance(value, list):
        at = int(part)
        inner, taken = _take(value[at], rest)
        return [*value[:at], inner, *value[at + 1 :]], taken
    return value, ABSENT


def reduce(event: JsonObject, capture: Capture) -> JsonObject:
    """Return a copy of ``event`` with every payload value reduced as its mode says.

    ``event`` is one as it was recorded, with every payload in full; it is not changed. A copy in
    which nothing is reduced has no ``redacted``.
    """
    redacted: JsonObject = {}
    found: JsonValue = event
    for place, is_input in _places(event):
        mode = capture.inputs if is_input else capture.outputs
        if mode != "full":
            without, taken = _take(found, place)
            if taken is not ABSENT:
                found = without
                redacted[join(place)] = _record(taken, mode)
    copy = dict(found) if isinstance(found, dict) else {}
    return {**copy, "redacted": redacted} if redacted else copy
