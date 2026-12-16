"""Rules of reachability and termination: PGV029 to PGV036.

The graphs of a process and their edges are those of ``processgrid.core.validator.graphs``. A route
that names no step of its graph is reported by PGV030 or PGV031 and is no edge; so that a broken
route does not also give a second diagnostic, a step with such a route counts as one from which an
end step may be reached (PGV033), and a graph whose ``start`` is broken has no reachable step to
report (PGV032).

The calls of PGV035 and PGV036 are the references of skills, agents and processes: the ``uses`` of
the steps of a process, of the elements of a composite skill and of the skills and guardrails of an
agent. A reference that does not resolve is no call. A cycle of calls is found by a depth-first
search in the order of the manifests and of their references; the reference that closes the cycle
is the one the search follows back to a manifest it is still inside. A path of PGV035 passes
through a ``parallel`` step only as its branches let it: with ``join: all`` every branch must
finish without calling the cycle, with ``join: first`` one branch. The ``body`` of a ``map`` stands
in the way only when the list always holds an item, by its literal or its ``minItems``: a ``map`` of
an empty list does not run it.

Every walk of a graph follows each step and edge a bounded number of times, so that the rules stay
linear in the size of a process.
"""

from collections.abc import Callable, Hashable, Iterable, Iterator
from dataclasses import dataclass

from processgrid.core.cel.checker import closest
from processgrid.core.diagnostics import Fix, Replacement, child
from processgrid.core.validator.context import Context
from processgrid.core.validator.graphs import WAITS, Graph, Process, Route, Step, as_object
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import process_scope


def _process(context: Context, manifest: Manifest) -> Process:
    """Return the graphs of ``manifest``, a process, made once; without the facts of its scope."""
    return context.memo((Process.of, manifest.source), lambda: Process.of(manifest.value["spec"]))


def _processes(context: Context) -> Iterator[tuple[Manifest, Process]]:
    for manifest in context.manifests:
        if manifest.kind == "Process":
            yield manifest, _process(context, manifest)


def _quoted(names: list[str]) -> str:
    return ", ".join(f"'{name}'" for name in names)


@rule("PGV029")
def identifier_repeated(context: Context) -> Iterator[Finding]:
    """Report every step whose identifier another step of the process has."""
    for manifest, process in _processes(context):
        named: dict[str, list[Step]] = {}
        for step in process.steps:
            named.setdefault(step.id, []).append(step)
        for step in process.steps:
            others = [other for other in named[step.id] if other is not step]
            if others:
                yield Finding(
                    source=manifest.source,
                    pointer=step.pointer,
                    message=(
                        f"The step identifier '{step.id}' is used again at {others[0].pointer}."
                    ),
                    fix="Rename one of the steps.",
                )


def _routes(graph: Graph) -> Iterator[Route]:
    yield Route(child(graph.pointer, "start"), graph.start)
    for step in graph.steps.values():
        yield from step.routes()


@rule("PGV030")
def route_names_no_step(context: Context) -> Iterator[Finding]:
    """Report a ``start`` or a route that names no step of the process."""
    for manifest, process in _processes(context):
        known = {step.id for step in process.steps}
        for graph in process.graphs:
            for route in _routes(graph):
                if route.target in known:
                    continue
                names = list(graph.steps)
                near = closest(route.target, names)
                text = f"Name an existing step: {_quoted(names)}."
                yield Finding(
                    source=manifest.source,
                    pointer=route.pointer,
                    message=f"No step is named '{route.target}'.",
                    fix=text if near is None else Fix(text, Replacement(route.pointer, near)),
                )


@rule("PGV031")
def route_leaves_its_graph(context: Context) -> Iterator[Finding]:
    """Report a ``start`` or a route that names a step of another graph of the process."""
    for manifest, process in _processes(context):
        for graph in process.graphs:
            for route in _routes(graph):
                if route.target in graph.steps:
                    continue
                other = next((s for s in process.steps if s.id == route.target), None)
                if other is not None:
                    yield Finding(
                        source=manifest.source,
                        pointer=route.pointer,
                        message=(
                            f"'{route.target}' is a step of {other.graph.pointer}, not of the graph"
                            " this step is in."
                        ),
                        fix=(
                            "Route to a step of the same graph; leave a sub-graph through an end"
                            " step."
                        ),
                    )


@rule("PGV032")
def step_unreachable(context: Context) -> Iterator[Finding]:
    """Report a step that is not reachable from the ``start`` of its graph."""
    for manifest, process in _processes(context):
        for graph in process.graphs:
            if graph.start not in graph.steps:
                continue
            reachable = graph.reachable()
            for step in graph.steps.values():
                if step not in reachable:
                    yield Finding(
                        source=manifest.source,
                        pointer=step.pointer,
                        message=f"The step '{step.id}' is never reached from '{graph.start}'.",
                        fix=f"Route to '{step.id}' from a step of its graph, or remove it.",
                    )


def reach[T: Hashable](
    starts: Iterable[T], follow: Callable[[T], Iterable[T]], bound: int
) -> list[T]:
    """Return ``starts`` and every node reached from them along ``follow``, each once, in order.

    The walk goes out one layer of edges at a time, keeping only the nodes not found before, so
    each node is followed once. With ``bound`` the number of nodes, every node reachable at all
    is found: each layer but the last holds a node not found before. The bound also ends a walk
    whose test of what was found has gone wrong.
    """
    found = dict.fromkeys(starts)
    layer = list(found)
    for _ in range(bound):
        layer = list(dict.fromkeys(t for node in layer for t in follow(node) if t not in found))
        found.update(dict.fromkeys(layer))
    return list(found)


def _may_end(graph: Graph) -> set[Step]:
    """Return the steps of ``graph`` from which an end step may be reached (see the module)."""
    steps = list(graph.steps.values())
    ending = [
        step
        for step in steps
        if step.kind == "end" or any(r.target not in graph.steps for r in step.routes())
    ]
    before: dict[Step, list[Step]] = {step: [] for step in steps}
    for step in steps:
        for target, _ in graph.edges(step):
            before[target].append(step)
    return set(reach(ending, before.__getitem__, len(steps)))


@rule("PGV033")
def no_way_out(context: Context) -> Iterator[Finding]:
    """Report a step from which no end step of its graph can be reached."""
    for manifest, process in _processes(context):
        for graph in process.graphs:
            ending = _may_end(graph)
            for step in graph.steps.values():
                if step not in ending:
                    yield Finding(
                        source=manifest.source,
                        pointer=step.pointer,
                        message=f"No end step can be reached from '{step.id}'.",
                        fix=(
                            "Give a step of the loop a case, a default or an onError that leads"
                            " to an end step."
                        ),
                    )


def components[T](nodes: list[T], edges: Callable[[T], list[T]]) -> list[list[T]]:
    """Return the strongly connected components of a graph that have a cycle.

    The components come in the order of their first node in ``nodes``, and the nodes of each in
    the order of ``nodes``. An edge to a node that is not among ``nodes`` is left out.
    """
    position = {id(node): at for at, node in enumerate(nodes)}
    adjacent = [
        [position[id(target)] for target in edges(node) if id(target) in position] for node in nodes
    ]
    found = [
        members
        for members in _strongly_connected(adjacent)
        if len(members) > 1 or members[0] in adjacent[members[0]]
    ]
    return [[nodes[at] for at in members] for members in sorted(found)]


def _strongly_connected(adjacent: list[list[int]]) -> Iterator[list[int]]:
    """Yield the strongly connected components of the graph ``adjacent``, each sorted.

    Tarjan's algorithm, with an explicit stack of the nodes being visited and the next of their
    edges to follow, so that a long chain does not exhaust the stack of the interpreter. Every node
    and edge is followed once.
    """
    order: dict[int, int] = {}
    low: dict[int, int] = {}
    held: list[int] = []
    holding: set[int] = set()

    def enter(node: int) -> None:
        order[node] = low[node] = len(order)
        held.append(node)
        holding.add(node)

    # Each turn follows an edge or leaves a node, so a walk takes at most one turn for each node
    # and edge; the count also ends a walk that has gone wrong.
    turns = len(adjacent) + sum(len(targets) for targets in adjacent)
    for root in range(len(adjacent)):
        if root in order:
            continue
        enter(root)
        visiting = [(root, 0)]
        taken = 0
        # A correct walk never uses up its turns: one more turn, or a count that never reaches
        # them, is the same walk; only a walk gone wrong is ended by the count.
        while visiting and taken < turns:  # pragma: no mutate - see above
            taken += 1  # pragma: no mutate - see above
            node, edge = visiting[-1]
            if edge < len(adjacent[node]):
                visiting[-1] = (node, edge + 1)
                target = adjacent[node][edge]
                if target not in order:
                    enter(target)
                    visiting.append((target, 0))
                elif target in holding:
                    low[node] = min(low[node], order[target])
                continue
            visiting.pop()
            if visiting:
                parent = visiting[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == order[node]:
                at = held.index(node)
                members = held[at:]
                del held[at:]
                holding.difference_update(members)
                yield sorted(members)


@rule("PGV034")
def loop_without_wait(context: Context) -> Iterator[Finding]:
    """Report a cycle of steps none of which waits or does work outside the graph."""
    for manifest, process in _processes(context):
        for graph in process.graphs:
            spinning = [step for step in graph.steps.values() if step.kind not in WAITS]

            def edges(step: Step, graph: Graph = graph) -> list[Step]:
                return [target for target, _ in graph.edges(step) if target.kind not in WAITS]

            for cycle in components(spinning, edges):
                names = sorted(step.id for step in cycle)
                first = next(step for step in cycle if step.id == names[0])
                yield Finding(
                    source=manifest.source,
                    pointer=first.pointer,
                    message=f"The steps {_quoted(names)} form a loop in which nothing waits.",
                    fix="Put a step that waits or calls a skill into the loop, or end it.",
                )


@dataclass(frozen=True, slots=True)
class Call:
    """A reference of a manifest that resolves: where it is written, and what it names."""

    caller: Manifest
    pointer: str
    callee: Manifest


CALLERS = frozenset({"Skill", "Agent", "Process"})
"""The kinds whose references are calls."""


def calls(context: Context, manifest: Manifest) -> list[Call]:
    """Return the calls of ``manifest``, a skill, an agent or a process, in document order."""
    found: list[Call] = []
    for reference in context.references(manifest):
        callee = context.target(manifest, reference.pointer)
        if callee is not None:
            found.append(Call(manifest, reference.pointer, callee))
    return found


def closing(
    members: list[Manifest], follow: Callable[[Manifest], list[Call]]
) -> Iterator[tuple[Call, list[Manifest]]]:
    """Yield every call among ``members`` that closes a cycle, with the cycle it closes.

    The search starts at the first of ``members`` and follows ``follow`` within them; the cycle
    begins and ends with the manifest the call names.
    """
    inside = {id(member) for member in members}
    path: list[Manifest] = []
    done: set[int] = set()

    def visit(manifest: Manifest) -> Iterator[tuple[Call, list[Manifest]]]:
        path.append(manifest)
        for call in follow(manifest):
            if id(call.callee) not in inside:
                continue
            on_path = [m for m in path if m is call.callee]
            if on_path:
                yield call, [*path[path.index(on_path[0]) :], call.callee]
            elif id(call.callee) not in done:
                yield from visit(call.callee)
        path.pop()
        done.add(id(manifest))

    for member in members:
        if id(member) not in done:
            yield from visit(member)


def _cycle(cycle: list[Manifest]) -> str:
    return " -> ".join(f"'{manifest.name}'" for manifest in cycle)


def _subprocess_calls(context: Context, manifest: Manifest) -> list[Call]:
    process = _process(context, manifest)
    pointers = {child(step.pointer, "uses") for step in process.steps if step.kind == "subprocess"}
    return [call for call in calls(context, manifest) if call.pointer in pointers]


def _finishes(graph: Graph, calling: set[str], never_empty: Callable[[Step], bool]) -> bool:
    """Return whether a run of ``graph`` can reach an end step without a call of ``calling``.

    ``calling`` holds the pointers of the ``uses`` of the ``subprocess`` steps that call a process
    of the cycle. A path passes through such a step only by making the call. It passes through a
    ``parallel`` step with ``join: all`` only when every branch can finish without such a call,
    since every branch runs to its end; with ``join: first`` when one branch can, since the step
    completes with the first branch and cancels the others. It passes through a ``map`` whose body
    cannot finish so only when the list may be empty, as ``never_empty`` says of the step: a ``map``
    of an empty list completes without running its body, and any other runs it to its end.
    """

    def passes(step: Step) -> bool:
        if step.kind == "subprocess":
            return child(step.pointer, "uses") not in calling
        if step.kind == "parallel":
            done = [_finishes(branch, calling, never_empty) for branch in step.graphs]
            return any(done) if step.value.get("join") == "first" else all(done)
        if step.kind == "map":
            return _finishes(step.graphs[0], calling, never_empty) or not never_empty(step)
        return True

    # Each step is judged once, so that a parallel step reached by many edges is walked once.
    passing = {step: passes(step) for step in graph.steps.values()}

    def after(step: Step) -> list[Step]:
        return [target for target, _ in graph.edges(step) if passing[target]]

    start = graph.steps.get(graph.start)
    found = reach([start] if start is not None and passing[start] else [], after, len(passing))
    return any(step.kind == "end" for step in found)


def _can_end(context: Context, manifest: Manifest, cycle: list[Manifest]) -> bool:
    """Return whether ``manifest`` can end without calling a process of ``cycle``."""
    on_cycle = {id(member) for member in cycle}
    calling = {
        call.pointer for call in _subprocess_calls(context, manifest) if id(call.callee) in on_cycle
    }

    def never_empty(step: Step) -> bool:
        # The scope is costly, and asked for only when the body of a map calls the cycle. Its
        # steps are its own: a step is the same in both by its pointer.
        scope = process_scope(context, manifest)
        return any(s.pointer == step.pointer and scope.never_empty(s) for s in scope.process.steps)

    return _finishes(_process(context, manifest).graphs[0], calling, never_empty)


@rule("PGV035")
def recursion_without_end(context: Context) -> Iterator[Finding]:
    """Report a cycle of subprocess calls that no process of the cycle can leave."""
    processes = [manifest for manifest in context.manifests if manifest.kind == "Process"]

    def follow(manifest: Manifest) -> list[Call]:
        return _subprocess_calls(context, manifest)

    def callees(manifest: Manifest) -> list[Manifest]:
        return [call.callee for call in follow(manifest)]

    for members in components(processes, callees):
        if any(_can_end(context, member, members) for member in members):
            continue
        for call, cycle in closing(members, follow):
            name = call.callee.name
            yield Finding(
                source=call.caller.source,
                pointer=call.pointer,
                message=f"The process '{name}' calls itself through {_cycle(cycle)} on every path.",
                fix=(
                    "Give one process of the cycle a path to an end step that does not call the"
                    " next."
                ),
            )


def _composite(manifest: Manifest) -> bool:
    implementation = as_object(as_object(manifest.value.get("spec")).get("implementation"))
    return implementation.get("kind") == "composite"


@rule("PGV036")
def calls_itself(context: Context) -> Iterator[Finding]:
    """Report a cycle of calls through a composite skill or an agent."""
    callers = [manifest for manifest in context.manifests if manifest.kind in CALLERS]

    def follow(manifest: Manifest) -> list[Call]:
        return calls(context, manifest)

    def callees(manifest: Manifest) -> list[Manifest]:
        return [call.callee for call in follow(manifest)]

    for members in components(callers, callees):
        if not any(m.kind == "Agent" or _composite(m) for m in members):
            continue
        for call, cycle in closing(members, follow):
            yield Finding(
                source=call.caller.source,
                pointer=call.pointer,
                message=f"'{call.callee.name}' calls itself through {_cycle(cycle)}.",
                fix="Remove the call that closes the cycle.",
            )
