"""Scope introspection: the variables an expression can read at its place, and their types.

``scope_at(context, process, step)`` is the function ``scope`` of "Scope introspection" of the
specification: the variables of the expressions of a step of a process, each with its schema.
It is defined for a step reachable from the start of its graph, and ``None`` for any other.

Behind it, ``ProcessScope`` holds what the scope of a process is computed from: the facts at
every step (``processgrid.core.validator.graphs``), the output type of every step ("The output
type of a step"), the result type of every sub-graph and the type of the item of every ``map``.
``variables`` gives the variables of every place that holds expressions, in every kind ("Other
positions"), as ``Variables``; ``places`` lists those places, with what each requires.

A type that the type profile rejects, or a reference that does not resolve, gives no type: the
variable it would type exists with the unconstrained type, and is marked unknown, so that no
expression that reads it is checked ("How the rules are applied").
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.cel import Checked
from processgrid.core.cel.ast import ListLit
from processgrid.core.cel.templates import Form, Whole
from processgrid.core.cel.types import is_list
from processgrid.core.diagnostics import child
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import TYPE_REFERENCE
from processgrid.core.validator.bundling import bundle
from processgrid.core.validator.checked import (
    ANYTHING,
    PLAIN,
    STEPS,
    Variables,
    check_string,
    record,
    value_type,
)
from processgrid.core.validator.composition import Composer, compose, spec_type
from processgrid.core.validator.context import Context
from processgrid.core.validator.extensions import available
from processgrid.core.validator.graphs import (
    ERROR,
    OUTPUT,
    Fact,
    Graph,
    Process,
    Step,
    as_list,
    as_object,
)
from processgrid.core.validator.resolve import Manifest

CLOSED_EMPTY: JsonObject = {"type": "object", "additionalProperties": False}
"""The closed, empty object: the input type of a skill or agent without ``input``."""

TIMESTAMP: JsonObject = {"type": "string", "format": "date-time"}
"""The schema of a timestamp of the expression profile."""

TEXT_TYPE: JsonObject = {"type": "string"}
"""The schema of a string."""

HEADERS: JsonObject = {"type": "object", "additionalProperties": TEXT_TYPE}
"""The schema of the headers of a request: a map of strings."""

RUN = "schemas/common/run.schema.json"
"""The schema of the shared values of runs, whose definitions hold ``error`` and ``runId``."""

ITEM = "item"
"""The name of the item of a ``map`` without ``as``."""


def _spec(manifest: Manifest) -> JsonObject:
    return as_object(manifest.value.get("spec"))


def declared(context: Context, manifest: Manifest, pointer: str) -> Type | None:
    """Return the type at the type position ``pointer`` of ``manifest``, if it may be used.

    What it takes from schema files is part of it (``bundle``). ``None`` when the type profile
    rejects it, a file it refers to cannot be used, or the files are not given: it gives no type.
    """
    return bundle(context, manifest, pointer).type


def signature(context: Context, manifest: Manifest, member: str) -> Type | None:
    """Return the input or output type, ``member``, of a skill, an agent or a process.

    A skill or an agent without ``input`` takes the closed, empty object.
    """
    if member not in _spec(manifest):
        return Type(CLOSED_EMPTY)
    return declared(context, manifest, f"/spec/{member}")


TYPED_ERROR = "/$defs/error"
"""The pointer of the schema of a typed error in the shared values of runs."""


def error_type(context: Context) -> Type:
    """Return the schema of a typed error, ``error`` of the shared values of runs."""
    # The one schema of a typed error: whatever the key of its memo, it is computed alike.
    key = (error_type,)  # pragma: no mutate
    return context.memo(
        key, lambda: spec_type(context.schemas, RUN, TYPED_ERROR)
    )  # pragma: no mutate - computed alike whatever the key


def _steps_type(entries: Mapping[str, tuple[str, Type | None]]) -> tuple[Type, frozenset[str]]:
    """Return the record of ``steps``, and the steps of it whose type is not known."""
    unknown = frozenset(f"{STEPS}.{name}" for name, (_, found) in entries.items() if found is None)

    def build(composer: Composer) -> JsonValue:
        properties = {
            name: record({outcome: composer.embed(found or ANYTHING)})
            for name, (outcome, found) in entries.items()
        }
        return record(properties)

    return compose(build), unknown


class ProcessScope:
    """The scope of every step of a process (see the module)."""

    def __init__(self, context: Context, manifest: Manifest) -> None:
        """Compute the facts at every reachable step of ``manifest``, a process."""
        self.context = context
        self.manifest = manifest
        spec = _spec(manifest)
        self.process = Process.of(spec)
        self.input = declared(context, manifest, "/spec/input")
        self.stateful = "state" in spec
        self.state = declared(context, manifest, "/spec/state") if self.stateful else None
        self.identifiers = frozenset(step.id for step in self.process.steps)
        self.handlers = {
            step.id: str(step.value["onError"]) if isinstance(step.value["onError"], str) else ""
            for step in self.process.steps
            if "onError" in step.value
        }
        self.facts: dict[Step, frozenset[Fact]] = {}
        for graph in self.process.graphs:
            if graph.holder is None:
                self.facts.update(self.process.facts(graph, frozenset()))
            elif graph.holder in self.facts:
                self.facts.update(self.process.facts(graph, self.facts[graph.holder]))
        self._outputs: dict[Step, Type | None] = {}
        self._results: dict[Graph, tuple[Type | None, bool]] = {}
        self._items: dict[Step, Type | None] = {}

    def _base(self) -> tuple[dict[str, Type], set[str]]:
        types = {"input": self.input or ANYTHING}
        unknown: set[str] = set() if self.input else {"input"}
        if self.stateful:
            types["state"] = self.state or ANYTHING
            unknown |= set() if self.state else {"state"}
        return types, unknown

    def variables(self, step: Step, *, failed: bool = False) -> Variables | None:
        """Return the variables of the expressions of ``step``; ``None`` when it is not reachable.

        With ``failed``, those of the failure of its ``onError``: ``steps`` holds its failure.
        """
        facts = self.facts.get(step)
        if facts is None:
            return None
        if failed:
            # The facts at a step never hold the step itself, so the step's own facts are none.
            kept = frozenset(f for f in facts if f[0] is not step)  # pragma: no mutate
            facts = kept | {(step, ERROR)}
        types, unknown = self._base()
        entries: dict[str, tuple[str, Type | None]] = {}
        for done, outcome in sorted(facts, key=lambda f: (f[0].id, len(f[0].pointer), f[1])):
            found = self.output(done) if outcome == OUTPUT else error_type(self.context)
            entries[done.id] = (outcome, found)
        types[STEPS], missing = _steps_type(entries)
        unknown |= missing
        for holder in self._holders(step):
            name = str(holder.value.get("as", ITEM))
            item = self.item(holder)
            types[name] = item or ANYTHING
            unknown |= set() if item else {name}
        return Variables(types, frozenset(unknown), self.identifiers, self.handlers)

    def initial(self) -> Variables:
        """Return the variables of ``initialState``: ``input`` only."""
        return Variables(
            {"input": self.input or ANYTHING}, frozenset() if self.input else frozenset({"input"})
        )

    @staticmethod
    def _holders(step: Step) -> list[Step]:
        """Return the ``map`` steps whose bodies hold ``step``, the outermost first."""
        holders: list[Step] = []
        holder = step.graph.holder
        while holder is not None:
            if holder.kind == "map":
                holders.insert(0, holder)
            holder = holder.graph.holder
        return holders

    def item(self, step: Step) -> Type | None:
        """Return the type of the item of the ``map`` step ``step``; ``None`` when it has none."""
        if step not in self._items:
            self._items[step] = self._item(step)
        return self._items[step]

    def _list(self, step: Step) -> Checked | None:
        """Return the checked ``items`` of the ``map`` step ``step``; ``None`` if not a list."""
        variables = self.variables(step)
        if variables is None:
            return None
        items = str(step.value.get("items"))
        context, manifest = self.context, self.manifest
        # The pointer and the form only key the memo of the check, which the place at "items"
        # shares; only the forms member and expression read differently from a manifest string.
        at = child(step.pointer, "items")  # pragma: no mutate
        # The same holds for the form given to the check.
        checked = check_string(context, manifest, at, items, PLAIN, variables)  # pragma: no mutate
        return checked if isinstance(checked, Checked) and is_list(checked.result.type) else None

    def never_empty(self, step: Step) -> bool:
        """Return whether the ``items`` of the ``map`` step ``step`` always hold an item.

        That is known of a list literal with an element, and of a list whose schema has a
        ``minItems`` of at least one. Of any other list, and of a step that is not reachable, it is
        not known.
        """
        checked = self._list(step)
        if checked is None:
            return False
        if isinstance(checked.shape, Whole) and isinstance(checked.shape.expr, ListLit):
            return bool(checked.shape.expr.elements)
        least = as_object(Type(checked.schema()).follow().schema).get("minItems")
        return isinstance(least, int | Decimal) and least >= 1

    def _item(self, step: Step) -> Type | None:
        checked = self._list(step)
        if checked is None:
            return None
        schema = checked.schema()
        if isinstance(schema, dict) and isinstance(schema.get("items"), dict):
            return Type(schema, "/items")
        return ANYTHING

    def output(self, step: Step) -> Type | None:
        """Return the output type of ``step``; ``None`` when it has none that may be used."""
        if step not in self._outputs:
            self._outputs[step] = self._output(step)
        return self._outputs[step]

    def _output(self, step: Step) -> Type | None:  # noqa: PLR0911 - one return for each kind
        context, manifest = self.context, self.manifest
        kind = step.kind
        if kind == "subprocess" and step.value.get("mode") == "detached":
            run_id = spec_type(context.schemas, RUN, "/$defs/runId")
            return compose(lambda composer: record({"runId": composer.embed(run_id)}))
        if kind in ("skill", "agent", "subprocess"):
            called = context.target(manifest, child(step.pointer, "uses"))
            return None if called is None else signature(context, called, "output")
        if kind == "map":
            body, _ = self.result(step.graphs[0])
            return (
                None
                if body is None
                else compose(lambda composer: {"type": "array", "items": composer.embed(body)})
            )
        if kind == "parallel":
            return self._parallel(step)
        if kind == "human":
            return declared(context, manifest, child(step.pointer, "form"))
        until = as_object(step.value.get("until"))
        if until.get("type") != "signal":
            return Type(CLOSED_EMPTY)
        if "payload" not in until:
            return ANYTHING
        return declared(context, manifest, child(child(step.pointer, "until"), "payload"))

    def _parallel(self, step: Step) -> Type | None:
        names = list(as_object(step.value.get("branches")))
        results = [self.result(graph)[0] for graph in step.graphs]
        if any(found is None for found in results):
            return None
        # A parallel step has one graph for each branch: the two lists have the same length.
        pairs = zip(names, results, strict=True)  # pragma: no mutate
        typed = [(name, found or ANYTHING) for name, found in pairs]
        if step.value.get("join") == "first":
            return compose(
                lambda composer: {
                    "anyOf": [
                        record({"branch": {"const": name}, "output": composer.embed(found)})
                        for name, found in typed
                    ]
                }
            )
        return compose(
            lambda composer: record({name: composer.embed(found) for name, found in typed})
        )

    def result(self, graph: Graph) -> tuple[Type | None, bool]:
        """Return the result type of the sub-graph ``graph``, and whether its union is no type.

        ``None`` when the output of one of its end steps has no type.
        """
        if graph not in self._results:
            self._results[graph] = self._result(graph)
        return self._results[graph]

    def _result(self, graph: Graph) -> tuple[Type | None, bool]:
        ends = sorted(
            (s for s in graph.reachable() if s.kind == "end" and "output" in s.value),
            key=lambda s: s.id,
        )
        distinct: list[Type] = []
        for end in ends:
            variables = self.variables(end)
            # The end steps of a graph whose holder is reachable are reachable themselves.
            assert variables is not None  # noqa: S101 - only such a graph has a result
            found = value_type(self.context, self.manifest, child(end.pointer, "output"), variables)
            if found is None:
                return None, False
            if not any(json_equal(found.document, other.document) for other in distinct):
                distinct.append(found)
        if not distinct:
            return ANYTHING, False
        if len(distinct) == 1:
            return distinct[0], False
        union = compose(lambda composer: {"anyOf": [composer.embed(t) for t in distinct]})
        if self.context.schemas.validate(union.schema, TYPE_REFERENCE) or check_profile(union):
            return ANYTHING, True
        return union, False


def process_scope(context: Context, manifest: Manifest) -> ProcessScope:
    """Return the scope of ``manifest``, a process, computed once."""
    return context.memo((process_scope, manifest.source), lambda: ProcessScope(context, manifest))


def scope_at(context: Context, process: Manifest, step: str) -> dict[str, JsonValue] | None:
    """Return the variables of the step ``step`` of ``process``, each with its schema.

    ``None`` when the process has no such step, or the step is not reachable. Where the process
    repeats the identifier, the first step of that identifier in document order is meant.
    """
    found = process_scope(context, process)
    for candidate in found.process.steps:
        if candidate.id == step:
            variables = found.variables(candidate)
            return None if variables is None else variables.schemas()
    return None


# --- composite and prompt skills -------------------------------------------------------------


def _elements(manifest: Manifest) -> list[JsonObject]:
    implementation = as_object(_spec(manifest).get("implementation"))
    return [as_object(e) for e in as_list(implementation.get("steps"))]


def element_variables(context: Context, manifest: Manifest, count: int | None = None) -> Variables:
    """Return the variables of a composite skill that see its first ``count`` elements.

    For an element, those listed before it; for the ``result``, every element: ``count`` is
    ``None``.
    """
    found = signature(context, manifest, "input")
    elements = _elements(manifest)
    entries: dict[str, tuple[str, Type | None]] = {}
    for index, element in enumerate(elements[:count]):
        called = context.target(manifest, f"/spec/implementation/steps/{index}/uses")
        entries[str(element.get("id"))] = (
            OUTPUT,
            None if called is None else signature(context, called, "output"),
        )
    steps, unknown = _steps_type(entries)
    identifiers = frozenset(str(element.get("id")) for element in elements)
    return Variables(
        {"input": found or ANYTHING, STEPS: steps},
        unknown if found else unknown | {"input"},
        identifiers,
    )


def input_variables(context: Context, manifest: Manifest) -> Variables:
    """Return the variables of a prompt implementation: ``input`` only."""
    found = signature(context, manifest, "input")
    return Variables({"input": found or ANYTHING}, frozenset() if found else frozenset({"input"}))


# --- triggers --------------------------------------------------------------------------------


_STEP_EVENTS = frozenset(
    {"step-completed", "step-failed", "task-created", "task-overdue", "task-answered"}
)


def trigger_context(context: Context, manifest: Manifest) -> Type | None:
    """Return the context type of a trigger, the type of ``trigger``; ``None`` when it has none.

    ``api`` and ``manual`` give no context to expressions; a context whose type depends on a
    type that may not be used, or on a reference or declaration that is not there, has none.
    """
    return context.memo(
        (trigger_context, manifest.source), lambda: _trigger_context(context, manifest)
    )


def payload_type(context: Context, manifest: Manifest) -> Type | None:
    """Return the payload type of a ``webhook`` or ``event`` trigger; ``{}`` without one."""
    if "payload" not in _spec(manifest):
        return ANYTHING
    return declared(context, manifest, "/spec/payload")


def _trigger_context(context: Context, manifest: Manifest) -> Type | None:  # noqa: PLR0911 - one return for each type
    spec = _spec(manifest)
    kind = spec.get("type")
    if kind in ("webhook", "event"):
        payload = payload_type(context, manifest)
        if payload is None:
            return None
        if kind == "webhook":
            return compose(
                lambda composer: record(
                    {
                        "payload": composer.embed(payload),
                        "headers": HEADERS,
                        "receivedAt": TIMESTAMP,
                    }
                )
            )
        return compose(
            lambda composer: record(
                {
                    "payload": composer.embed(payload),
                    "topic": TEXT_TYPE,
                    "id": TEXT_TYPE,
                    "publishedAt": TIMESTAMP,
                }
            )
        )
    if kind == "schedule":
        return Type(record({"scheduledFor": TIMESTAMP, "firedAt": TIMESTAMP}))
    if kind == "condition":
        source = context.target(manifest, "/spec/source/uses")
        value = None if source is None else signature(context, source, "output")
        return (
            None
            if value is None
            else compose(
                lambda composer: record({"value": composer.embed(value), "observedAt": TIMESTAMP})
            )
        )
    if kind == "state":
        return _state_context(context, manifest)
    if kind == "channel":
        # Only a declaration the trigger sees: another version of a package may declare the same.
        found = (available(context, manifest, "triggerTypes") or {}).get(str(spec.get("channel")))
        return (
            None if found is None else declared(context, found.holder, found.pointer + "/context")
        )
    return None


def _state_context(context: Context, manifest: Manifest) -> Type | None:
    spec = _spec(manifest)
    watched = context.target(manifest, "/spec/process")
    if watched is None:
        return None
    events = {str(event) for event in as_list(spec.get("events"))}
    state = signature(context, watched, "state") if "state" in _spec(watched) else None
    if "state" in _spec(watched) and state is None:
        return None
    error = error_type(context)
    # The root of the shared values of runs refers to the run identifier, so the pointer of the
    # identifier and the empty pointer give the same type.
    run_id = spec_type(context.schemas, RUN, "/$defs/runId")  # pragma: no mutate

    def build(composer: Composer) -> JsonValue:
        embed = composer.embed
        run: JsonObject = {"id": embed(run_id), "process": TEXT_TYPE, "version": TEXT_TYPE}
        required = ["id", "process", "version"]
        if "run-failed" in events:
            run["error"] = embed(error)
            required += ["error"] if events == {"run-failed"} else []
        members: dict[str, JsonValue] = {
            "event": {"type": "string", "enum": list[JsonValue](sorted(events))},
            "run": record(run, required),
        }
        needed = ["event", "run"]
        if events & _STEP_EVENTS:
            members["step"] = record({"id": TEXT_TYPE, "output": {}, "error": embed(error)}, ["id"])
            needed += ["step"] if events <= _STEP_EVENTS else []
        if state is not None:
            members["state"] = embed(state)
            needed.append("state")
        return record(members, needed)

    return compose(build)


def trigger_variables(context: Context, manifest: Manifest) -> Variables:
    """Return the variables of the expressions of a trigger: ``trigger`` only."""
    found = trigger_context(context, manifest)
    return Variables(
        {"trigger": found or ANYTHING}, frozenset() if found else frozenset({"trigger"})
    )


# --- the places that hold expressions --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Place:
    """A place that holds expressions: its pointer, its value and its variables.

    ``requires`` is the type that the place, one string, must have (``PGV023``): ``bool``,
    ``list``, ``timestamp``, ``string`` or ``text``, a type that a template can embed; ``None`` for
    a place of any value. ``form`` is the form of the value when it is a string: ``member`` where it
    may be absent.
    """

    pointer: str
    value: JsonValue
    variables: Variables
    requires: str | None = None
    # Only the forms member and expression read differently from a manifest string.
    form: Form = PLAIN  # pragma: no mutate


def _members(
    at: str, value: JsonObject, variables: Variables, /, **wanted: str | None
) -> Iterator[Place]:
    """Yield the places of the members ``wanted`` of ``value``, each with the type it requires."""
    for member, requires in wanted.items():
        if member in value:
            yield Place(child(at, member), value[member], variables, requires)


def _failure(at: str, failure: JsonObject, variables: Variables) -> Iterator[Place]:
    yield from _members(at, failure, variables, message="text", payload=None)


def _step_places(step: Step, variables: Variables, failed: Variables | None) -> Iterator[Place]:
    value, at = step.value, step.pointer
    kind = step.kind
    if kind in ("skill", "agent", "subprocess"):
        yield from _members(at, value, variables, **{"with": None})
    elif kind == "branch":
        for index, case in enumerate(as_list(value.get("cases"))):
            yield from _members(
                child(child(at, "cases"), index), as_object(case), variables, when="bool"
            )
    elif kind == "map":
        yield from _members(at, value, variables, items="list")
    elif kind == "wait":
        until = as_object(value.get("until"))
        yield from _members(
            child(at, "until"), until, variables, timestamp="timestamp", condition="bool"
        )
    elif kind == "human":
        yield from _members(at, value, variables, title="text", instructions="text")
        yield from _assignees(at, value, variables)
        timeout = as_object(value.get("onTimeout"))
        yield from _assignees(child(at, "onTimeout"), timeout, variables)
        yield from _members(child(at, "onTimeout"), timeout, variables, answer=None)
    elif kind == "set":
        # A value that is absent assigns nothing.
        for name, assigned in as_object(value.get("assign")).items():
            yield Place(child(child(at, "assign"), name), assigned, variables, form="member")
    elif kind == "end":
        yield from _members(at, value, variables, output=None)
        yield from _failure(child(at, "fail"), as_object(value.get("fail")), variables)
    handler = value.get("onError")
    if isinstance(handler, dict) and failed is not None:
        yield from _failure(child(at, "onError"), handler, failed)


def _assignees(at: str, value: JsonObject, variables: Variables) -> Iterator[Place]:
    for index, assignee in enumerate(as_list(value.get("assignees"))):
        yield Place(child(child(at, "assignees"), index), assignee, variables, "string")


def _process_places(context: Context, manifest: Manifest) -> Iterator[Place]:
    found = process_scope(context, manifest)
    yield from _members("/spec", _spec(manifest), found.initial(), initialState=None)
    for step in found.process.steps:
        variables = found.variables(step)
        if variables is not None:
            yield from _step_places(step, variables, found.variables(step, failed=True))


def _skill_places(context: Context, manifest: Manifest) -> Iterator[Place]:
    implementation = as_object(_spec(manifest).get("implementation"))
    at = "/spec/implementation"
    if implementation.get("kind") == "composite":
        elements = _elements(manifest)
        for index, element in enumerate(elements):
            variables = element_variables(context, manifest, index)
            yield from _members(f"{at}/steps/{index}", element, variables, **{"with": None})
        yield from _members(at, implementation, element_variables(context, manifest), result=None)
    elif implementation.get("kind") == "prompt":
        yield from _members(at, implementation, input_variables(context, manifest), variables=None)


def _trigger_places(context: Context, manifest: Manifest) -> Iterator[Place]:
    spec = _spec(manifest)
    variables = trigger_variables(context, manifest)
    yield from _members("/spec", spec, variables, input=None, filter="bool", condition="bool")
    yield from _members("/spec/source", as_object(spec.get("source")), variables, **{"with": None})


def places(context: Context, manifest: Manifest) -> tuple[Place, ...]:
    """Return every place of ``manifest`` that holds expressions and has a scope, in order."""
    walkers = {"Process": _process_places, "Skill": _skill_places, "Trigger": _trigger_places}
    walker = walkers.get(manifest.kind)
    if walker is None:
        return ()
    return context.memo((places, manifest.source), lambda: tuple(walker(context, manifest)))
