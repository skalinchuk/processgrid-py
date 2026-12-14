"""Manifests valid under their schemas, for the tests of static validation."""

from processgrid.core._json import JsonObject, JsonValue

API = "processgrid/v1alpha1"

RECORD: JsonObject = {
    "type": "object",
    "properties": {"vialId": {"type": "string"}},
    "required": ["vialId"],
    "additionalProperties": False,
}


def skill(
    name: str = "measure-ph",
    version: str = "1.0.0",
    *,
    template: JsonValue = "Measure the pH.",
    input_type: JsonValue = None,
) -> JsonObject:
    """Return a prompt skill."""
    return {
        "apiVersion": API,
        "kind": "Skill",
        "metadata": {"name": name, "version": version},
        "spec": {
            "description": "Measures.",
            "input": RECORD if input_type is None else input_type,
            "output": {"type": "number"},
            "effects": ["model.invoke"],
            "connections": {"analyser": "model-provider"},
            "implementation": {
                "kind": "prompt",
                "model": {"connection": "analyser"},
                "template": template,
            },
        },
    }


def process(uses: str = "measure-ph@^1", *, kind: str = "skill", name: str = "check") -> JsonObject:
    """Return a process of one step that calls ``uses``, then ends."""
    return {
        "apiVersion": API,
        "kind": "Process",
        "metadata": {"name": name, "version": "1.0.0"},
        "spec": {
            "input": RECORD,
            "output": {"type": "object", "additionalProperties": False},
            "start": "measure",
            "steps": {
                "measure": {"kind": kind, "uses": uses, "with": {}, "next": "done"},
                "done": {"kind": "end", "output": {}},
            },
        },
    }


def environment(name: str = "bench") -> JsonObject:
    """Return an environment with nothing in it."""
    return {"apiVersion": API, "kind": "Environment", "metadata": {"name": name}, "spec": {}}


def package(name: str = "lab", version: str = "1.0.0", **spec: JsonValue) -> JsonObject:
    """Return a package descriptor."""
    return {
        "apiVersion": API,
        "kind": "Package",
        "metadata": {"name": name, "version": version},
        "spec": dict(spec),
    }
