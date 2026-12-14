"""Manifests of every kind and a way to check them, for the tests of the rules of kinds."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from types import ModuleType

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.documents import Parsed
from processgrid.core.validator import Document, Environment, Link, World, validate
from processgrid.core.validator.context import Context
from processgrid.core.validator.engine import accept
from processgrid.core.validator.registry import rules_of
from processgrid.core.validator.values import member

SCHEMAS = _spec.schema_set()
API = "processgrid/v1alpha1"
OUTPUT: JsonObject = {"type": "object", "properties": {}, "additionalProperties": False}
MODEL: JsonObject = {"model": "model-provider"}


def _envelope(kind: str, name: str, spec: JsonObject, version: str | None) -> JsonObject:
    metadata: JsonObject = {"name": name}
    if version is not None:
        metadata["version"] = version
    return {"apiVersion": API, "kind": kind, "metadata": metadata, "spec": spec}


def prompt(
    name: str = "ask",
    *,
    effects: Sequence[str] = ("model.invoke",),
    connections: JsonObject | None = None,
    model: str = "model",
    version: str = "1.0.0",
    **implementation: JsonValue,
) -> JsonObject:
    """Return a prompt skill."""
    return _envelope(
        "Skill",
        name,
        {
            "description": "Answers.",
            "output": OUTPUT,
            "effects": list(effects),
            "connections": dict(MODEL if connections is None else connections),
            "implementation": {
                "kind": "prompt",
                "model": {"connection": model},
                "template": "Answer.",
                **implementation,
            },
        },
        version,
    )


def code(
    name: str = "run",
    *,
    effects: Sequence[str] = (),
    connections: JsonObject | None = None,
    version: str = "1.0.0",
    **implementation: JsonValue,
) -> JsonObject:
    """Return a code skill of the runtime python, unless ``implementation`` says otherwise.

    A member of ``implementation`` given as ``None`` is left out.
    """
    spec: JsonObject = {
        "description": "Runs.",
        "output": OUTPUT,
        "effects": list(effects),
        "implementation": {
            "kind": "code",
            "runtime": "python",
            "function": "run",
            "source": {"file": "run.py"},
            **implementation,
        },
    }
    spec["implementation"] = {
        key: value for key, value in member(spec, "implementation").items() if value is not None
    }
    if connections is not None:
        spec["connections"] = connections
    return _envelope("Skill", name, spec, version)


def composite(
    name: str,
    steps: Sequence[JsonObject],
    *,
    effects: Sequence[str] = (),
    connections: JsonObject | None = None,
) -> JsonObject:
    """Return a composite skill of ``steps``."""
    spec: JsonObject = {
        "description": "Chains.",
        "output": OUTPUT,
        "effects": list(effects),
        "implementation": {"kind": "composite", "steps": list(steps), "result": "${ {} }"},
    }
    if connections is not None:
        spec["connections"] = connections
    return _envelope("Skill", name, spec, "1.0.0")


def element(identifier: str, uses: str, **more: JsonValue) -> JsonObject:
    """Return an element of a composite skill."""
    return {"id": identifier, "uses": uses, **more}


def remote(name: str, adapter: str, **implementation: JsonValue) -> JsonObject:
    """Return a remote skill through ``adapter``."""
    return _envelope(
        "Skill",
        name,
        {
            "description": "Calls.",
            "output": OUTPUT,
            "effects": ["network.write"],
            "implementation": {
                "kind": "remote",
                "adapter": adapter,
                "endpoint": "https://tools.example/",
                **implementation,
            },
        },
        "1.0.0",
    )


def agent(
    name: str = "reader",
    *,
    skills: Sequence[str] = (),
    approvals: Sequence[str] = (),
    guardrails: Sequence[str] = (),
    model: str = "model",
    **policy: JsonValue,
) -> JsonObject:
    """Return an agent."""
    rules: JsonObject = {"maxTurns": 2, **policy}
    if approvals:
        rules["approvals"] = [{"effect": effect} for effect in approvals]
    if guardrails:
        rules["guardrails"] = [{"uses": uses, "check": "input"} for uses in guardrails]
    spec: JsonObject = {
        "description": "Reads.",
        "model": {"connection": model},
        "instructions": "Read.",
        "output": OUTPUT,
        "policy": rules,
    }
    if skills:
        spec["skills"] = list(skills)
    return _envelope("Agent", name, spec, "1.0.0")


def process(name: str = "intake", *steps: JsonObject, version: str = "1.0.0") -> JsonObject:
    """Return a process whose steps are ``steps``, each followed by the next, then an end."""
    graph: JsonObject = {}
    names = [f"s{index}" for index in range(len(steps))] + ["done"]
    for index, step in enumerate(steps):
        graph[names[index]] = {**step, "next": names[index + 1]}
    graph["done"] = {"kind": "end", "output": {}}
    return _envelope(
        "Process",
        name,
        {"input": OUTPUT, "output": OUTPUT, "start": names[0], "steps": graph},
        version,
    )


def call(kind: str, uses: str) -> JsonObject:
    """Return a step of ``kind`` (skill, agent or subprocess) that calls ``uses``."""
    return {"kind": kind, "uses": uses}


def connection(name: str, kind: str, **spec: JsonValue) -> JsonObject:
    """Return a connection of the type ``kind``."""
    return _envelope("Connection", name, {"type": kind, **spec}, None)


def model_connection(name: str = "bench-model") -> JsonObject:
    """Return a ``model-provider`` connection."""
    return connection(name, "model-provider", configuration={"provider": "example", "model": "m"})


def environment(name: str = "bench", **spec: JsonValue) -> JsonObject:
    """Return an environment."""
    return _envelope("Environment", name, dict(spec), None)


def package(name: str = "lab", version: str = "1.0.0", /, **spec: JsonValue) -> JsonObject:
    """Return a package descriptor."""
    return _envelope("Package", name, dict(spec), version)


def policy(name: str, environments: Sequence[str], **gates: JsonValue) -> JsonObject:
    """Return a policy of ``gates`` for ``environments``."""
    return _envelope(
        "Policy", name, {"environments": list(environments), "gates": dict(gates)}, None
    )


def suite(name: str, uses: str, *, kind: str = "agent", **spec: JsonValue) -> JsonObject:
    """Return a suite of the agent or process ``uses``; ``metrics`` maps names to (class, uses)."""
    return _envelope(
        "EvalSuite",
        name,
        {
            "target": {"kind": kind, "uses": uses},
            "dataset": {"file": "cases.jsonl"},
            "metrics": {},
            **spec,
        },
        None,
    )


def metric(kind: str, uses: str) -> JsonObject:
    """Return a metric of the class ``kind`` scored by ``uses``."""
    return {"class": kind, "uses": uses, "threshold": Decimal("0.5")}


def trigger(
    name: str,
    kind: str,
    process_name: str = "intake",
    channel: str = "stable",
    /,
    **spec: JsonValue,
) -> JsonObject:
    """Return a trigger of the type ``kind`` that starts ``process_name`` on ``channel``."""
    return _envelope(
        "Trigger",
        name,
        {"type": kind, "target": {"process": process_name, "channel": channel}, **spec},
        None,
    )


def world(
    manifests: Mapping[str, JsonValue],
    *,
    files: Mapping[str, bytes | Link] | None = None,
    environment: Environment | None = None,
    now: datetime | None = None,
) -> World:
    """Return the world of ``manifests`` and the contexts given."""
    documents = tuple(Document(name, Parsed(value)) for name, value in manifests.items())
    return World(documents, files, environment, None, now)


def context_of(
    manifests: Mapping[str, JsonValue],
    *,
    files: Mapping[str, bytes | Link] | None = None,
    environment: Environment | None = None,
) -> Context:
    """Return the context of the manifests, every one of which its schema must accept."""
    found, problems = accept(world(manifests, files=files, environment=environment), SCHEMAS)
    assert problems == [], problems
    return found


def check(
    module: ModuleType,
    manifests: Mapping[str, JsonValue],
    *,
    files: Mapping[str, bytes | Link] | None = None,
    environment: Environment | None = None,
    now: datetime | None = None,
) -> list[Diagnostic]:
    """Return what the rules of ``module`` report; the schemas must accept every manifest."""
    given = world(manifests, files=files, environment=environment, now=now)
    found = validate(given, SCHEMAS, rules_of(module))
    assert not [d for d in found if d.code.startswith("PGS")], found
    return found


def where(found: list[Diagnostic]) -> list[tuple[str, str | None, str]]:
    """Return the code, source and pointer of each diagnostic."""
    return [(d.code, d.source, d.pointer) for d in found]


def said(found: list[Diagnostic]) -> list[tuple[str, str, str | None]]:
    """Return the code, message and fix of each diagnostic."""
    return [(d.code, d.message, d.fix.description if d.fix else None) for d in found]
