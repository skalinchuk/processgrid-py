"""The graphs of a process, their edges, and the facts at each step.

A process has one graph, at ``/spec``; a ``map`` step has one more, its ``body``, and a ``parallel``
step one for each branch ("Steps and their identifiers"). The edges of a graph are those of "The
facts at a step": a **completion edge** from a step to its ``next``, or for a ``branch`` to the
``next`` of each case and to its ``default``, and a **failure edge** to its ``onError`` when that
is a step identifier. A route that names no step of the graph it is written in is not an edge.

``Process.facts`` computes the facts *F* at every step of a graph, the greatest solution of the
equations of that section, by starting from every fact and removing what a contribution does not
hold until nothing changes. A fact is a step and the way it ended, ``output`` or ``error``; a
step is named by its object, so that the facts of a process with a repeated identifier are still
about one step each.
"""

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import child

OUTPUT = "output"
ERROR = "error"

COMPLETES_WITH_OUTPUT = frozenset(
    {"skill", "agent", "map", "parallel", "subprocess", "wait", "human"}
)
"""The kinds whose completion edge leaves their output in the facts."""

WAITS = frozenset({"skill", "agent", "subprocess", "wait", "human"})
"""The kinds that wait or do work outside the graph, which every cycle must pass through."""


def as_object(value: JsonValue) -> JsonObject:
    """Return ``value`` when it is an object, and the empty object otherwise."""
    return value if isinstance(value, dict) else {}


def as_list(value: JsonValue) -> list[JsonValue]:
    """Return ``value`` when it is an array, and the empty array otherwise."""
    return value if isinstance(value, list) else []


@dataclass(frozen=True, slots=True)
class Route:
    """A member of a step that names a step: where it is written, the name, and whether it fails."""

    pointer: str
    target: str
    failure: bool = False


@dataclass(eq=False)
class Step:
    """A step of a graph: its identifier, its pointer in the manifest and its value."""

    id: str
    pointer: str
    value: JsonObject
    graph: "Graph"
    graphs: "list[Graph]" = field(default_factory=list["Graph"])

    @property
    def kind(self) -> str:
        """The kind of the step."""
        return str(self.value.get("kind"))

    def routes(self) -> Iterator[Route]:
        """Yield every member of the step that names a step, in document order."""
        if self.kind == "branch":
            for index, case in enumerate(as_list(self.value.get("cases"))):
                yield from self._route(child(child(self.pointer, "cases"), index), as_object(case))
            yield from self._route(self.pointer, self.value, "default")
        else:
            yield from self._route(self.pointer, self.value)
        target = self.value.get("onError")
        if isinstance(target, str):
            yield Route(child(self.pointer, "onError"), target, failure=True)

    @staticmethod
    def _route(at: str, value: JsonObject, member: str = "next") -> Iterator[Route]:
        target = value.get(member)
        if isinstance(target, str):
            yield Route(child(at, member), target)


type Fact = tuple[Step, str]
"""A step and how it ended: ``output`` or ``error``."""


@dataclass(eq=False)
class Graph:
    """A graph: where it is written, its ``start``, its steps and the step that holds it."""

    pointer: str
    start: str
    steps: dict[str, Step]
    holder: Step | None

    def edges(self, step: Step) -> list[tuple[Step, bool]]:
        """Return the steps of this graph that ``step`` routes to, each with whether it fails."""
        return [
            (self.steps[route.target], route.failure)
            for route in step.routes()
            if route.target in self.steps
        ]

    def reachable(self) -> list[Step]:
        """Return the steps reachable from ``start``, in document order."""
        seen: set[str] = set()
        pending = [self.start] if self.start in self.steps else []
        while pending:
            identifier = pending.pop()
            if identifier not in seen:
                seen.add(identifier)
                pending += [target.id for target, _ in self.edges(self.steps[identifier])]
        return [step for step in self.steps.values() if step.id in seen]


def _contribution(facts: frozenset[Fact], step: Step, failure: bool) -> frozenset[Fact]:
    # The facts at a step never hold the step itself: a first visit comes by a path without it.
    kept = frozenset(fact for fact in facts if fact[0] is not step)  # pragma: no mutate
    if failure:
        return kept | {(step, ERROR)}
    if step.kind in COMPLETES_WITH_OUTPUT:
        return kept | {(step, OUTPUT)}
    return kept


@dataclass(eq=False)
class Process:
    """The graphs and steps of a process (see the module)."""

    graphs: list[Graph]
    steps: list[Step]

    @classmethod
    def of(cls, spec: JsonValue) -> "Process":
        """Return the graphs of the ``spec`` of a process valid under its schema."""
        process = cls([], [])
        process._graph(as_object(spec), "/spec", None)
        return process

    def _graph(self, value: JsonObject, at: str, holder: Step | None) -> Graph:
        graph = Graph(at, str(value.get("start")), {}, holder)
        self.graphs.append(graph)
        for identifier, member in as_object(value.get("steps")).items():
            step = Step(identifier, child(child(at, "steps"), identifier), as_object(member), graph)
            graph.steps[identifier] = step
            self.steps.append(step)
            if step.kind == "map":
                body = child(step.pointer, "body")
                step.graphs.append(self._graph(as_object(step.value.get("body")), body, step))
            elif step.kind == "parallel":
                branches = child(step.pointer, "branches")
                for name, branch in as_object(step.value.get("branches")).items():
                    step.graphs.append(self._graph(as_object(branch), child(branches, name), step))
        return graph

    def facts(self, graph: Graph, initial: frozenset[Fact]) -> dict[Step, frozenset[Fact]]:
        """Return the facts at every reachable step of ``graph``, from its ``initial`` facts."""
        reachable = graph.reachable()
        every = frozenset((step, outcome) for step in self.steps for outcome in (OUTPUT, ERROR))
        incoming: dict[Step, list[tuple[Step, bool]]] = {step: [] for step in reachable}
        for step in reachable:
            for target, failure in graph.edges(step):
                incoming[target].append((step, failure))
        facts = dict.fromkeys(reachable, every)
        # A worklist from the top: a step is computed again only when a step before it changed.
        # The contributions are monotone, so this reaches the same greatest fixed point as
        # computing every step in rounds, with work in proportion to the edges, not their square.
        pending = deque(reachable)
        queued = set(reachable)
        while pending:
            step = pending.popleft()
            queued.discard(step)
            found = initial if step.id == graph.start else every
            for source, failure in incoming[step]:
                found &= _contribution(facts[source], source, failure)
            if found != facts[step]:
                facts[step] = found
                for target, _ in graph.edges(step):
                    if target not in queued:
                        # Marking it only spares duplicates in the worklist.
                        queued.add(target)  # pragma: no mutate - spares duplicates only
                        pending.append(target)
        return facts
