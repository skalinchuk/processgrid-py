"""Agents and processes in the place of a skill, each called in a run of its own.

Agents run as steps of a run. One that a skill step, an element of a composite, a tool or a
guardrail calls gets a run of the process that is made here: it takes the input of the agent, calls
the agent, and ends with its output.

The process passes both on in expressions, and no expression reads a value whose type says nothing,
such as ``{}``. The input is at hand, so the process takes one of the JSON type that it has. The
output is not, so the process returns it as the member of an object, which can be read whole.
"""

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.types import Untyped, from_schema
from processgrid.core.digests import value_digest
from processgrid.core.interpreter import Manifests, PinnedManifest
from processgrid.core.interpreter.events import RunPin, model_json
from processgrid.core.interpreter.manifests import Callee, Program
from processgrid.core.schema.types import Type
from processgrid.core.validator.calls import needs_of
from processgrid.core.validator.values import items, member, spec_of
from processgrid.runtime.deployment import API_VERSION, Bindings, Deployment, bind

_NAME = "called-agent"
CALLED = "call-"
"""How the identifiers of the runs of called agents and processes begin."""


def called_run(key: str, attempt: int) -> str:
    """Return the identifier of the run of a call: the same for each delivery of an attempt."""
    return CALLED + hashlib.sha256(f"{key} {attempt}".encode()).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class CalledRun:
    """A run that a call may have started: what it runs, and the connections it has."""

    id: str
    pin: RunPin
    bindings: Bindings


def called_runs(
    program: Program, callee: Callee, key: str, attempt: int, bindings: Bindings
) -> Iterator[CalledRun]:
    """Yield the runs that a call of ``callee``, which has ``bindings``, may have started."""
    if callee.pin.kind != "Skill":
        yield CalledRun(called_run(key, attempt), callee.pin, bindings)
        return
    implementation = member(spec_of(callee.manifest), "implementation")
    if implementation.get("kind") == "composite":
        for index, each in enumerate(items(implementation, "steps")):
            element = each if isinstance(each, dict) else {}
            inner = program.resolve(callee.manifest, f"/spec/implementation/steps/{index}/uses")
            bound = bind(element, needs_of(program.context, inner.manifest).names(), bindings)
            yield from called_runs(program, inner, f"{key}/{element['id']}", attempt, bound)


_MEMBER = "output"
_HOLDER: JsonObject = {
    "type": "object",
    "properties": {_MEMBER: {}},
    "required": [_MEMBER],
    "additionalProperties": False,
}


@dataclass(frozen=True, slots=True)
class AgentRun:
    """What a run of a called agent is started with."""

    manifests: Manifests
    process: RunPin
    pins: list[JsonValue]
    member: str | None
    """The member of the output of the run that is the output of the agent, if it is not all."""


def _untyped(schema: JsonValue) -> bool:
    return isinstance(from_schema(Type(schema)), Untyped)


def _type_of(value: JsonValue) -> JsonObject:
    """Return a type of ``value`` that an expression can read."""
    if isinstance(value, dict):
        return {"type": "object", "properties": {}, "additionalProperties": True}
    if isinstance(value, list):
        return {"type": "array", "items": {}}
    # A boolean is an integer too, in Python.
    names = ((bool, "boolean"), (int, "integer"), (Decimal, "number"), (str, "string"))
    return {"type": next((name for kind, name in names if isinstance(value, kind)), "null")}


def _name(deployment: Deployment, package: str, version: str) -> str:
    """Return the name of the process: one that no process of the package has."""
    name, number = _NAME, 1
    while ("Process", package, name, version) in deployment.contents:
        number += 1
        name = f"{_NAME}-{number}"
    return name


def agent_run(
    deployment: Deployment, pin: RunPin, pins: list[JsonValue], given: JsonValue
) -> AgentRun:
    """Return what a run of the agent of ``pin`` with the input ``given`` is started with.

    ``pins`` are the resolutions that the agent reaches.
    """
    package, version = pin.package, pin.version
    agent = next(
        each.manifest
        for each in deployment.pinned
        if each.package == package
        and each.manifest["kind"] == "Agent"
        and member(each.manifest, "metadata") | {"name": pin.name, "version": version}
        == member(each.manifest, "metadata")
    )
    spec = member(agent, "spec")
    # A range has no build metadata.
    reference = f"{pin.name}@{version.partition('+')[0]}"
    closed: JsonObject = {"type": "object", "additionalProperties": False}
    call: JsonObject = {"kind": "agent", "uses": reference, "with": "${ input }", "next": "done"}
    output, whole = spec["output"], "${ steps.call.output }"
    wrapped = _untyped(output)
    if wrapped:
        output, whole = _HOLDER, "${ steps.call }"
    done: JsonObject = {"kind": "end", "output": whole}
    taken = spec.get("input", closed)
    name = _name(deployment, package, version)
    process: JsonObject = {
        "apiVersion": API_VERSION,
        "kind": "Process",
        "metadata": {"name": name, "version": version},
        "spec": {
            "input": _type_of(given) if _untyped(taken) else taken,
            "output": output,
            "start": "call",
            "steps": {"call": call, "done": done},
        },
    }
    digest = value_digest(process)
    # The types come from a manifest with a digest, so every number of them has a canonical form.
    assert isinstance(digest, str)  # noqa: S101 - see above
    resolution: JsonObject = {"from": package, "reference": reference, **model_json(pin)}
    return AgentRun(
        Manifests(
            [*deployment.pinned, PinnedManifest(package, process)], deployment.context.schemas
        ),
        RunPin(kind="Process", package=package, name=name, version=version, digest=digest),
        [resolution, *(each for each in pins if each != resolution)],
        _MEMBER if wrapped else None,
    )
