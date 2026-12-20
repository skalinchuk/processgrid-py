"""Payload capture: what a copy of a history that leaves the engine shows (``E-RED-2`` and on)."""

from dataclasses import dataclass
from typing import Literal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import Canonical, canonical
from processgrid.core.diagnostics import join
from processgrid.core.digests import file_digest

type Mode = Literal["full", "digest", "none"]
"""How much of a payload is kept."""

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


def _record(value: JsonValue, mode: Mode) -> JsonObject:
    """Return the redaction record of ``value``."""
    form = canonical(value) if mode == "digest" else None
    if isinstance(form, Canonical):
        return {"capture": "digest", "digest": file_digest(form.data), "length": len(form.data)}
    # A number that canonical JSON cannot hold leaves no digest, so nothing is kept.
    return {"capture": "none"}


def reduce(event: JsonObject, capture: Capture) -> JsonObject:
    """Return a copy of ``event`` with every payload value reduced as its mode says.

    ``event`` is one as it was recorded, with every payload in full; it is not changed. A copy in
    which nothing is reduced has no ``redacted``. A list is gone through once, however long it is.
    """
    redacted: JsonObject = {}

    def reduced(holder: JsonObject, name: str, mode: Mode, *place: str | int) -> JsonObject:
        """Return ``holder``, which is at ``place``, with its member ``name`` reduced."""
        if mode == "full" or name not in holder:
            return holder
        redacted[join((*place, name))] = _record(holder[name], mode)
        return {**holder, name: None}

    kind, copy = str(event["type"]), dict(event)
    if kind in _INPUTS:
        copy = reduced(copy, _INPUTS[kind], capture.inputs)
    if kind in _OUTPUTS:
        copy = reduced(copy, _OUTPUTS[kind], capture.outputs)
    copy = reduced(copy, "state", capture.outputs)
    trigger, error = copy.get("trigger"), copy.get("error")
    if isinstance(trigger, dict):
        copy["trigger"] = reduced(trigger, "context", capture.inputs, "trigger")
    if isinstance(error, dict):
        copy["error"] = reduced(error, "payload", capture.outputs, "error")
    items, calls = copy.get("items"), copy.get("toolCalls")
    if isinstance(items, list) and capture.inputs != "full":
        for index, item in enumerate(items):
            redacted[join(("items", index))] = _record(item, capture.inputs)
        copy["items"] = list[JsonValue]([None] * len(items))
    if isinstance(calls, list):
        copy["toolCalls"] = [
            reduced(each, "arguments", capture.outputs, "toolCalls", index)
            if isinstance(each, dict)
            else each
            for index, each in enumerate(calls)
        ]
    return {**copy, "redacted": redacted} if redacted else copy
