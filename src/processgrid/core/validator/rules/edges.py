"""The rules of "Type-check of every edge": ``PGV021`` to ``PGV024``.

An edge is a place where a value produced by one part of the manifests is received by a position
that has a type. ``edges`` lists every edge of the table of that section, with its source and its
target; each side is a type, or ``None`` when it gives none that may be used, because the type
profile rejects it, a reference does not resolve, or an expression of the value is not well typed
("How the rules are applied"). An edge with a side that is ``None`` is not checked.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked
from processgrid.core.cel.templates import Whole
from processgrid.core.cel.types import (
    BOOL,
    TIMESTAMP,
    describe,
    is_embeddable,
    is_list,
    is_string,
)
from processgrid.core.diagnostics import child
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.composition import Composer, compose, spec_type
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import NotAssignable, OverLimit, Verdict
from processgrid.core.validator.checked import ANYTHING, Variables, record, value_type
from processgrid.core.validator.context import Context
from processgrid.core.validator.graphs import Step, as_list
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest, Resolved
from processgrid.core.validator.rules.expressions import checked_strings
from processgrid.core.validator.scope import (
    ProcessScope,
    declared,
    element_variables,
    payload_type,
    places,
    process_scope,
    signature,
    trigger_context,
    trigger_variables,
)

VERDICT: JsonObject = record({"pass": {"type": "boolean"}, "reason": {"type": "string"}}, ["pass"])
"""The type of the verdict of a guardrail."""

SCORE: JsonObject = {
    "type": "object",
    "properties": {"score": {"type": "number", "minimum": 0, "maximum": 1}},
    "required": ["score"],
    "additionalProperties": True,
}
"""The type the output of a metric's skill is assignable to."""

METRIC_INPUT = "schemas/evals/metric-input.schema.json"
"""The schema of the input of a metric's skill."""


@dataclass(frozen=True, slots=True)
class Edge:
    """An edge: where it is reported, its two sides, and what the target is, for the message.

    ``refused`` gives the reason of an edge that is not assignable whatever its types: a payload
    given where the error type has none.
    """

    source: str
    pointer: str
    value: Type | None
    target: Type | None
    what: str
    refused: str | None = None


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _spec(manifest: Manifest) -> JsonObject:
    return _object(manifest.value.get("spec"))


def _input(context: Context, called: Manifest | None) -> Type | None:
    return None if called is None else signature(context, called, "input")


def _output(context: Context, called: Manifest | None) -> Type | None:
    return None if called is None else signature(context, called, "output")


def _with(
    context: Context, manifest: Manifest, at: str, value: JsonObject, variables: Variables
) -> tuple[str, Type | None]:
    """Return where the ``with`` of ``value`` is reported, and its type; ``{}`` without one."""
    if "with" not in value:
        return at, Type(record({}))
    pointer = child(at, "with")
    return pointer, value_type(context, manifest, pointer, variables)


def _failure(
    context: Context, manifest: Manifest, at: str, failure: JsonObject, variables: Variables
) -> Iterator[Edge]:
    errors = _object(_spec(manifest).get("errors"))
    name = failure.get("error")
    if not isinstance(name, str) or name not in errors:
        return
    if "payload" in failure:
        pointer = child(at, "payload")
        value = value_type(context, manifest, pointer, variables)
    else:
        value = Type(record({}))
    what = f"the payload type of '{name}'"
    if "payload" in _object(errors[name]):
        target = declared(context, manifest, f"/spec/errors/{name}/payload")
        yield Edge(manifest.source, at, value, target, what)
    elif "payload" in failure:
        refused = f"the error type '{name}' has no payload type, so a failure of it has no payload"
        yield Edge(manifest.source, at, value, ANYTHING, what, refused)


def _step_edges(
    context: Context, manifest: Manifest, found: ProcessScope, step: Step
) -> Iterator[Edge]:
    variables = found.variables(step)
    if variables is None:
        return
    value, at = step.value, step.pointer
    if step.kind in ("skill", "agent", "subprocess"):
        called = context.target(manifest, child(at, "uses"))
        pointer, source = _with(context, manifest, at, value, variables)
        name = value.get("uses")
        yield Edge(
            manifest.source, pointer, source, _input(context, called), f"the input of '{name}'"
        )
    elif step.kind == "end" and step.graph.holder is None and "output" in value:
        pointer = child(at, "output")
        source = value_type(context, manifest, pointer, variables)
        target = declared(context, manifest, "/spec/output")
        yield Edge(manifest.source, pointer, source, target, "the output type of the process")
    elif step.kind == "set":
        yield from _assignments(context, manifest, found, step, variables)
    elif step.kind == "human":
        timeout = _object(value.get("onTimeout"))
        # The schema of a step allows an answer only to the action complete.
        if "answer" in timeout:
            pointer = child(child(at, "onTimeout"), "answer")
            source = value_type(context, manifest, pointer, variables)
            target = declared(context, manifest, child(at, "form"))
            yield Edge(manifest.source, pointer, source, target, "the form type of the step")
    if step.kind == "end" and isinstance(value.get("fail"), dict):
        yield from _failure(context, manifest, child(at, "fail"), _object(value["fail"]), variables)
    handler = value.get("onError")
    failed = found.variables(step, failed=True)
    if isinstance(handler, dict) and failed is not None:
        yield from _failure(context, manifest, child(at, "onError"), handler, failed)


def _assignments(
    context: Context, manifest: Manifest, found: ProcessScope, step: Step, variables: Variables
) -> Iterator[Edge]:
    state = None if found.state is None else found.state.follow()
    fields = _object(_object(state.schema).get("properties")) if state is not None else {}
    for name in _object(step.value.get("assign")):
        if state is not None and name in fields:
            pointer = child(child(step.pointer, "assign"), name)
            # A value that is absent assigns nothing, so the type is that of the field it reads.
            source = value_type(context, manifest, pointer, variables, "member")
            target = state.child("properties", name)
            yield Edge(manifest.source, pointer, source, target, f"the state field '{name}'")


def _process_edges(context: Context, manifest: Manifest) -> Iterator[Edge]:
    found = process_scope(context, manifest)
    spec = _spec(manifest)
    if "initialState" in spec and found.state is not None:
        pointer = "/spec/initialState"
        source = value_type(context, manifest, pointer, found.initial())
        yield Edge(manifest.source, pointer, source, found.state, "the state type")
    for step in found.process.steps:
        yield from _step_edges(context, manifest, found, step)


def _trigger_edges(context: Context, manifest: Manifest) -> Iterator[Edge]:
    spec = _spec(manifest)
    kind = spec.get("type")
    variables = trigger_variables(context, manifest)
    if kind == "condition":
        source_at = "/spec/source"
        source = _object(spec.get("source"))
        called = context.target(manifest, "/spec/source/uses")
        pointer, value = _with(context, manifest, source_at, source, variables)
        yield Edge(
            manifest.source, pointer, value, _input(context, called), "the input of the source"
        )
    if kind in ("api", "manual"):
        return
    if "input" in spec:
        pointer = "/spec/input"
        value = value_type(context, manifest, pointer, variables)
    elif kind in ("webhook", "event"):
        pointer, value = "/spec", payload_type(context, manifest)
    elif kind == "channel":
        given = trigger_context(context, manifest)
        found = None if given is None else given.follow()
        members = _object(_object(found.schema).get("properties")) if found is not None else {}
        payload = found.child("properties", "payload") if found and "payload" in members else None
        pointer, value = "/spec", payload or (Type(record({})) if found else None)
    else:
        pointer, value = "/spec", Type(record({}))
    for reference in context.references(manifest):
        if reference.pointer == "/spec/target/process":
            resolution = context.resolve(manifest, reference)
            targets = resolution.manifests if isinstance(resolution, Resolved) else ()
            for target in targets:
                what = f"the input type of '{target.name}' {target.version}"
                yield Edge(
                    manifest.source, pointer, value, signature(context, target, "input"), what
                )


def _skill_edges(context: Context, manifest: Manifest) -> Iterator[Edge]:
    implementation = _object(_spec(manifest).get("implementation"))
    if implementation.get("kind") != "composite":
        return
    elements = as_list(implementation.get("steps"))
    for index, element in enumerate(elements):
        at = f"/spec/implementation/steps/{index}"
        called = context.target(manifest, child(at, "uses"))
        variables = element_variables(context, manifest, index)
        pointer, value = _with(context, manifest, at, _object(element), variables)
        what = f"the input of '{_object(element).get('uses')}'"
        yield Edge(manifest.source, pointer, value, _input(context, called), what)
    pointer = "/spec/implementation/result"
    variables = element_variables(context, manifest)
    value = value_type(context, manifest, pointer, variables)
    target = signature(context, manifest, "output")
    yield Edge(manifest.source, pointer, value, target, "the output type of the skill")


def _agent_edges(context: Context, manifest: Manifest) -> Iterator[Edge]:
    guardrails = _object(_spec(manifest).get("policy")).get("guardrails")
    for index, guardrail in enumerate(guardrails if isinstance(guardrails, list) else []):
        pointer = f"/spec/policy/guardrails/{index}/uses"
        called = context.target(manifest, pointer)
        check = str(_object(guardrail).get("check"))
        value = signature(context, manifest, check)
        what = f"the input of the guardrail '{_object(guardrail).get('uses')}'"
        yield Edge(manifest.source, pointer, value, _input(context, called), what)
        verdict = _output(context, called)
        yield Edge(manifest.source, pointer, verdict, Type(VERDICT), "the verdict type")


def _metric_input(context: Context, manifest: Manifest) -> Type | None:
    """Return the input of a metric for the target of the suite ``manifest``.

    It is the schema of the input of a metric, with the types of the target in their places.
    ``None`` when the target does not resolve or a type of it may not be used.
    """
    target = context.target(manifest, "/spec/target/uses")
    given, returned = _input(context, target), _output(context, target)
    if given is None or returned is None:
        return None
    contract = spec_type(context.schemas, METRIC_INPUT)

    def build(composer: Composer) -> JsonValue:
        def put(member: str, types: JsonObject) -> JsonObject:
            schema = _object(composer.embed(contract.child("properties", member).follow()))
            return {**schema, "properties": {**_object(schema["properties"]), **types}}

        root = _object(composer.embed(contract))
        output = composer.embed(returned)
        case = put("case", {"input": composer.embed(given), "expected": output})
        observation = put("observation", {"output": output})
        return {**root, "properties": {"case": case, "observation": observation}}

    return compose(build)


def _suite_edges(context: Context, manifest: Manifest) -> Iterator[Edge]:
    contract = _metric_input(context, manifest)
    for metric in _object(_spec(manifest).get("metrics")):
        pointer = child(child("/spec/metrics", metric), "uses")
        called = context.target(manifest, pointer)
        yield Edge(
            manifest.source, pointer, contract, _input(context, called), "the metric's input"
        )
        yield Edge(manifest.source, pointer, _output(context, called), Type(SCORE), "a score")


def edges(context: Context) -> list[tuple[Edge, Verdict]]:
    """Return every edge whose sides both have a type, with what assignability answers."""

    def compute() -> list[tuple[Edge, Verdict]]:
        walkers = {
            "Process": _process_edges,
            "Trigger": _trigger_edges,
            "Skill": _skill_edges,
            "Agent": _agent_edges,
            "EvalSuite": _suite_edges,
        }
        found: list[tuple[Edge, Verdict]] = []
        for manifest in context.manifests:
            walker = walkers.get(manifest.kind)
            for edge in walker(context, manifest) if walker is not None else ():
                if edge.value is None or edge.target is None:
                    continue
                if edge.refused is not None:
                    found.append((edge, NotAssignable("", "", edge.refused)))
                else:
                    found.append((edge, assignable(edge.value, edge.target)))
        return found

    return context.memo((edges,), compute)  # pragma: no mutate - one value for one validation


@rule("PGV021")
def not_assignable(context: Context) -> Iterator[Finding]:
    """Report an edge whose source is not assignable to its target."""
    for edge, verdict in edges(context):
        if isinstance(verdict, NotAssignable):
            reason = verdict.reason.rstrip(".")
            yield Finding(
                source=edge.source,
                pointer=edge.pointer,
                message=(
                    f"The value is not assignable to {edge.what}: at '{verdict.source_pointer}' of"
                    f" the value and '{verdict.target_pointer}' of the type, {reason}."
                ),
                fix=f"Change the value or the type so that {reason} no longer holds.",
            )


@rule("PGV022")
def assignability_undecided(context: Context) -> Iterator[Finding]:
    """Report an edge whose assignability the engine could not decide within its resources."""
    for edge, verdict in edges(context):
        if isinstance(verdict, OverLimit):
            yield Finding(
                source=edge.source,
                pointer=edge.pointer,
                message=(
                    f"The engine could not decide whether the value is assignable to {edge.what}."
                ),
                fix="Simplify the patterns of the two types.",
            )


def _required(requires: str, checked: Checked) -> bool:
    """Whether the whole value ``checked`` has the type ``requires`` names."""
    found = checked.result.type
    if requires == "bool":
        return found == BOOL
    if requires == "list":
        return is_list(found)
    if requires == "text":
        return is_embeddable(found)
    if requires == "timestamp":
        schema = checked.schema()
        dated = isinstance(schema, dict) and schema.get("format") == "date-time"
        return found == TIMESTAMP or (is_string(found) and dated)
    return is_string(found)


_EXPECTED = {
    "bool": "bool",
    "list": "a list",
    "timestamp": "timestamp, or a string of the format date-time",
    "string": "string",
    "text": "string, int, double or bool",
}


@rule("PGV023")
def position_type(context: Context) -> Iterator[Finding]:
    """Report a whole-value expression that does not have the type its position requires."""
    for manifest in context.manifests:
        for place in places(context, manifest):
            if place.requires is None:
                continue
            for pointer, _, checked in checked_strings(context, manifest, place):
                if not (isinstance(checked, Checked) and isinstance(checked.shape, Whole)):
                    continue
                if not _required(place.requires, checked):
                    expected = _EXPECTED[place.requires]
                    yield Finding(
                        source=manifest.source,
                        pointer=pointer,
                        message=(
                            f"The expression has the type {describe(checked.result.type)},"
                            f" but {expected} is required here."
                        ),
                        fix=f"Write an expression of type {expected}.",
                        span=checked.shape.expr.span,
                    )


@rule("PGV024", severity="warning")
def result_without_type(context: Context) -> Iterator[Finding]:
    """Warn that the end steps of a sub-graph give outputs whose types form no union."""
    for manifest in context.manifests:
        if manifest.kind != "Process":
            continue
        found = process_scope(context, manifest)
        for step in found.process.steps:
            if step not in found.facts:
                continue
            for graph in step.graphs:
                if found.result(graph)[1]:
                    yield Finding(
                        source=manifest.source,
                        pointer=step.pointer,
                        message=(
                            f"The end steps of {graph.pointer} give outputs of types that form no"
                            " discriminated union; the result has no type."
                        ),
                        fix=(
                            "Give every end step an output of the same type, or a discriminating"
                            " member."
                        ),
                    )
