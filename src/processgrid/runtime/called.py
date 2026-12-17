"""An agent in the place of a skill, as a process of one step that calls it.

Agents run as steps of a run. One that a skill step, an element of a composite, a tool or a
guardrail calls gets a run of its own, of the process that is made here: it takes the input of the
agent, calls the agent, and ends with its output.
"""

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.digests import value_digest
from processgrid.core.interpreter import Manifests, PinnedManifest
from processgrid.core.interpreter.events import RunPin, model_json
from processgrid.core.validator.values import member
from processgrid.runtime.deployment import API_VERSION, Deployment

_NAME = "called-agent"


def agent_process(
    deployment: Deployment, pin: RunPin, pins: list[JsonValue]
) -> tuple[Manifests, RunPin, list[JsonValue]]:
    """Return the manifests, the process and the pins of a run of the agent of ``pin``.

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
    done: JsonObject = {"kind": "end", "output": "${ steps.call.output }"}
    process: JsonObject = {
        "apiVersion": API_VERSION,
        "kind": "Process",
        "metadata": {"name": _NAME, "version": version},
        "spec": {
            "input": spec.get("input", closed),
            "output": spec["output"],
            "start": "call",
            "steps": {"call": call, "done": done},
        },
    }
    digest = value_digest(process)
    # The types come from a manifest with a digest, so every number of them has a canonical form.
    assert isinstance(digest, str)  # noqa: S101 - see above
    resolution: JsonObject = {"from": package, "reference": reference, **model_json(pin)}
    others = [
        each for each in deployment.pinned if member(each.manifest, "metadata")["name"] != _NAME
    ]
    manifests = Manifests([*others, PinnedManifest(package, process)], deployment.context.schemas)
    return (
        manifests,
        RunPin(kind="Process", package=package, name=_NAME, version=version, digest=digest),
        [resolution, *(each for each in pins if each != resolution)],
    )
