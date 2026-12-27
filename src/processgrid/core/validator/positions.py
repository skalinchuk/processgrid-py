"""Where a manifest refers to other manifests and to files, and what each position allows.

The schemas say which members are references (``manifest-reference.schema.json``), names of
manifests (``name.schema.json``) and file references (``file-reference.schema.json``); the chapters
of the kinds say what each of them names. This module states both together, for a manifest that is
valid under the schema of its kind:

- ``references``: every reference ``name@range`` and every name of a manifest, with the kinds its
  position allows. Wherever a manifest calls a skill (a step of kind ``skill``, an element of a
  composite skill, a skill or a guardrail of an agent) a ``Skill``, an ``Agent`` or a ``Process``
  may stand ("Agents and processes as skills").
- ``file_references``: every path of a file of the package that a manifest names, with whether
  its member requires the file to be text (instructions, a prompt template).
"""

from collections.abc import Iterator
from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import child

VERSIONED_KINDS = frozenset({"Skill", "Agent", "Process", "Package"})
"""The kinds whose metadata has a required version: a version takes part in their identity."""

CALLABLE = ("Skill", "Agent", "Process")
"""The kinds that may stand where a skill is called."""

_STEP_KINDS = {"skill": CALLABLE, "agent": ("Agent",), "subprocess": ("Process",)}
_TARGET_KINDS = {"agent": "Agent", "process": "Process"}


@dataclass(frozen=True, slots=True)
class Reference:
    """A reference or a name of a manifest, at ``pointer``, and the kinds its position allows.

    ``ranged`` is true for a reference ``name@range``, false for a name without a range.
    """

    pointer: str
    text: str
    kinds: tuple[str, ...]
    ranged: bool

    @property
    def name(self) -> str:
        """The name the reference or name gives."""
        return self.text.split("@", 1)[0]

    @property
    def range(self) -> str | None:
        """The range of a reference; ``None`` for a name."""
        return self.text.split("@", 1)[1] if self.ranged and "@" in self.text else None


@dataclass(frozen=True, slots=True)
class FileReference:
    """A path of a file of the package, the string at ``pointer``; ``text`` when it must be text."""

    pointer: str
    path: str
    text: bool


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _ref(at: str, value: JsonValue, kinds: tuple[str, ...]) -> Iterator[Reference]:
    if isinstance(value, str):
        yield Reference(at, value, kinds, ranged=True)


def _name(at: str, value: JsonValue, kind: str) -> Iterator[Reference]:
    if isinstance(value, str):
        yield Reference(at, value, (kind,), ranged=False)


def _graph(graph: JsonObject, at: str) -> Iterator[Reference]:
    steps = child(at, "steps")
    for identifier, value in _object(graph.get("steps")).items():
        step = _object(value)
        here = child(steps, identifier)
        kind = step.get("kind")
        if kind in _STEP_KINDS:
            yield from _ref(child(here, "uses"), step.get("uses"), _STEP_KINDS[str(kind)])
        elif kind == "map":
            yield from _graph(_object(step.get("body")), child(here, "body"))
        elif kind == "parallel":
            branches = child(here, "branches")
            for branch, body in _object(step.get("branches")).items():
                yield from _graph(_object(body), child(branches, branch))


def _skill(spec: JsonObject) -> Iterator[Reference]:
    implementation = _object(spec.get("implementation"))
    if implementation.get("kind") == "composite":
        for index, element in enumerate(_list(implementation.get("steps"))):
            at = f"/spec/implementation/steps/{index}/uses"
            yield from _ref(at, _object(element).get("uses"), CALLABLE)


def _agent(spec: JsonObject) -> Iterator[Reference]:
    for index, entry in enumerate(_list(spec.get("skills"))):
        yield from _ref(f"/spec/skills/{index}", entry, CALLABLE)
    guardrails = _list(_object(spec.get("policy")).get("guardrails"))
    for index, guardrail in enumerate(guardrails):
        at = f"/spec/policy/guardrails/{index}/uses"
        yield from _ref(at, _object(guardrail).get("uses"), CALLABLE)


def _trigger(spec: JsonObject) -> Iterator[Reference]:
    yield from _name("/spec/target/process", _object(spec.get("target")).get("process"), "Process")
    if spec.get("type") == "condition":
        yield from _ref("/spec/source/uses", _object(spec.get("source")).get("uses"), ("Skill",))
    if spec.get("type") == "state":
        yield from _name("/spec/process", spec.get("process"), "Process")


def _suite(spec: JsonObject) -> Iterator[Reference]:
    target = _object(spec.get("target"))
    kind = _TARGET_KINDS.get(str(target.get("kind")))
    if kind is not None:
        yield from _ref("/spec/target/uses", target.get("uses"), (kind,))
    for metric, value in _object(spec.get("metrics")).items():
        at = child(child("/spec/metrics", metric), "uses")
        yield from _ref(at, _object(value).get("uses"), ("Skill",))


def _environment(spec: JsonObject) -> Iterator[Reference]:
    for local, binding in _object(spec.get("connections")).items():
        at = child(child("/spec/connections", local), "connection")
        yield from _name(at, _object(binding).get("connection"), "Connection")
    channels = _object(spec.get("channels"))
    for member, kind in (("processes", "Process"), ("agents", "Agent")):
        for name in _object(channels.get(member)):
            yield from _name(child(f"/spec/channels/{member}", name), name, kind)


def _policy(spec: JsonObject) -> Iterator[Reference]:
    for index, name in enumerate(_list(spec.get("environments"))):
        yield from _name(f"/spec/environments/{index}", name, "Environment")
    gates = _object(spec.get("gates"))
    for gate in ("evaluation", "performance"):
        for index, name in enumerate(_list(_object(gates.get(gate)).get("suites"))):
            yield from _name(f"/spec/gates/{gate}/suites/{index}", name, "EvalSuite")
    yield from _name(
        "/spec/gates/drift/suite", _object(gates.get("drift")).get("suite"), "EvalSuite"
    )
    for index, name in enumerate(_list(_object(spec.get("canary")).get("suites"))):
        yield from _name(f"/spec/canary/suites/{index}", name, "EvalSuite")


def references(manifest: JsonValue) -> tuple[Reference, ...]:
    """Return every reference and name of a manifest valid under its schema, in document order."""
    data = _object(manifest)
    spec = _object(data.get("spec"))
    kind = data.get("kind")
    if kind == "Process":
        return tuple(_graph(spec, "/spec"))
    walkers = {
        "Skill": _skill,
        "Agent": _agent,
        "Trigger": _trigger,
        "EvalSuite": _suite,
        "Environment": _environment,
        "Policy": _policy,
    }
    walker = walkers.get(str(kind))
    return tuple(walker(spec)) if walker is not None else ()


def _file(at: str, value: JsonValue, *, text: bool) -> Iterator[FileReference]:
    path = _object(value).get("file")
    if isinstance(path, str):
        yield FileReference(child(at, "file"), path, text)


def _skill_files(spec: JsonObject) -> Iterator[FileReference]:
    implementation = _object(spec.get("implementation"))
    yield from _file("/spec/implementation/template", implementation.get("template"), text=True)
    source = _object(implementation.get("source"))
    yield from _file("/spec/implementation/source", source, text=False)
    for index, include in enumerate(_list(source.get("include"))):
        yield from _file(f"/spec/implementation/source/include/{index}", include, text=False)


def file_references(manifest: JsonValue) -> tuple[FileReference, ...]:
    """Return every file reference of a manifest valid under its schema, in document order."""
    data = _object(manifest)
    spec = _object(data.get("spec"))
    kind = data.get("kind")
    if kind == "Skill":
        return tuple(_skill_files(spec))
    if kind == "Agent":
        return tuple(_file("/spec/instructions", spec.get("instructions"), text=True))
    if kind == "EvalSuite":
        return tuple(_file("/spec/dataset", spec.get("dataset"), text=False))
    return ()
