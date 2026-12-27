"""The observation of a run, built from its history (``H-EVAL-2``).

``output`` comes from ``run.completed`` and ``error`` from ``run.failed``; ``path``, for a process,
is the step of the last frame of the activation of every ``step.completed`` and ``step.failed``, in
the order of the history, and for an agent the empty list; ``toolCalls`` has one entry for each
dispatched call: each ``agent.tool-call-completed``, and each ``agent.tool-call-failed`` that has a
request (a failure with none is a call rejected before it was made), with the name and version of
the skill pinned in the request of the same activation, turn and index, its ``arguments`` as
``input``, and the ``output`` or ``error`` of the result; ``latency`` is the time of the final
event less that of ``run.started``, in whole milliseconds rounded down; ``tokens`` add up the usage
of every completed model call. The cost of a run is not in its history: the engine accounts for it
and hands it in.
"""

import math
from collections.abc import Sequence
from fractions import Fraction

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.budgets import Money
from processgrid.core.evaluation.exact import count
from processgrid.core.interpreter.identifiers import parse_activation
from processgrid.core.validator.instants import instant

FINAL = ("run.completed", "run.failed")
"""The final events of a run that has an observation."""

_STEP_ENDS = ("step.completed", "step.failed")
_TOOL_ENDS = ("agent.tool-call-completed", "agent.tool-call-failed")
_MILLISECONDS = 1000


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _tokens(usage: JsonObject, name: str) -> int:
    """Return a count of tokens of the usage of a model call; ``ValueError`` when it is none."""
    found = count(usage.get(name))
    if found is None:
        raise ValueError(f"the usage {name} {usage.get(name)!r} of a model call is not a count")
    return found


def _call(event: JsonObject) -> tuple[JsonValue, JsonValue, JsonValue]:
    return event.get("activation"), event.get("turn"), event.get("index")


def observe(history: Sequence[JsonObject], *, process: bool, cost: Money) -> JsonObject:
    """Return the observation of the run whose events are ``history``, oldest first.

    ``process`` tells whether the run is of a process; a run of an agent has no path. ``ValueError``
    when the history does not begin with ``run.started`` and end with a final event, a completed
    tool call has no request, or the usage of a completed model call gives no count of tokens (an
    integral decimal such as ``300.0`` counts as the integer it is).
    """
    if len(history) < 2 or history[0].get("type") != "run.started":
        raise ValueError("a history begins with run.started and ends with its final event")
    final = history[-1]
    if final.get("type") not in FINAL:
        raise ValueError(f"the history ends with {final.get('type')!r}, not a final event")
    observation: JsonObject = {}
    if final["type"] == "run.completed":
        observation["output"] = final.get("output")
    else:
        observation["error"] = final.get("error")
    path: list[JsonValue] = []
    calls: list[JsonValue] = []
    requests: dict[tuple[JsonValue, JsonValue, JsonValue], JsonObject] = {}
    tokens = {"input": 0, "output": 0}
    for event in history:
        kind = event.get("type")
        if kind in _STEP_ENDS and process:
            path.append(parse_activation(str(event.get("activation"))).step)
        elif kind == "agent.tool-call-requested":
            requests[_call(event)] = event
        elif kind in _TOOL_ENDS:
            call = _tool_call(event, requests)
            if call is not None:
                calls.append(call)
        elif kind == "agent.model-call-completed":
            usage = _object(event.get("usage"))
            tokens["input"] += _tokens(usage, "inputTokens")
            tokens["output"] += _tokens(usage, "outputTokens")
    elapsed = instant(str(final.get("time"))) - instant(str(history[0].get("time")))
    observation["path"] = path
    observation["toolCalls"] = calls
    observation["latency"] = _floor_milliseconds(elapsed)
    observation["tokens"] = {"input": tokens["input"], "output": tokens["output"]}
    observation["cost"] = dict(cost.to_json())
    return observation


def _floor_milliseconds(seconds: Fraction) -> int:
    return math.floor(seconds * _MILLISECONDS)


def _tool_call(
    event: JsonObject, requests: dict[tuple[JsonValue, JsonValue, JsonValue], JsonObject]
) -> JsonObject | None:
    """Return the tool call that ``event`` ends, ``None`` for a call that was rejected.

    Only a dispatched call counts: a failure with no request of the same activation, turn and
    index is a call the engine rejected without making it, and is no tool call. A completed call
    with no request is an error.
    """
    request = requests.get(_call(event))
    if request is None:
        if event["type"] == "agent.tool-call-failed":
            return None
        raise ValueError(f"the tool call {_call(event)!r} has a result and no request")
    skill = _object(request.get("skill"))
    call: JsonObject = {
        "skill": skill.get("name"),
        "version": skill.get("version"),
        "input": request.get("arguments"),
    }
    if event["type"] == "agent.tool-call-completed":
        call["output"] = event.get("output")
    else:
        call["error"] = event.get("error")
    return call
