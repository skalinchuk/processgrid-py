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
is the one the search follows back to a manifest it is still inside.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from processgrid.core.cel.checker import closest
from processgrid.core.diagnostics import Fix, Replacement, child
from processgrid.core.validator.context import Context
from processgrid.core.validator.graphs import WAITS, Graph, Process, Route, Step, as_object
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import process_scope


def _processes(context: Context) -> Iterator[tuple[Manifest, Process]]:
    for manifest in context.manifests:
        if manifest.kind == "Process":
            yield manifest, process_scope(context, manifest).process


def _quoted(names: list[str]) -> str:
    return ", ".join(f"'{name}'" for name in names)


@rule("PGV029")
def identifier_repeated(context: Context) -> Iterator[Finding]:
    """Report every step whose identifier another step of the process has."""
    for manifest, process in _processes(context):
        for step in process.steps:
            others = [other for other in process.steps if other.id == step.id and other is not step]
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


def reach[T](starts: list[T], follow: Callable[[T], list[T]], bound: int) -> list[T]:
    """Return ``starts`` and every node reached from them along ``follow``, in ``bound`` steps.

    With ``bound`` the number of nodes, every node reachable at all is reached.
    """
    found = list(starts)
    for _ in range(bound):
        found += [target for node in found for target in follow(node) if target not in found]
    return found


def _may_end(graph: Graph) -> list[Step]:
    """Return the steps of ``graph`` from which an end step may be reached (see the module)."""
    steps = list(graph.steps.values())
    ending = [
        step
        for step in steps
        if step.kind == "end" or any(r.target not in graph.steps for r in step.routes())
    ]

    def before(step: Step) -> list[Step]:
        return [other for other in steps if any(t is step for t, _ in graph.edges(other))]

    return reach(ending, before, len(steps))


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

    def targets(at: int) -> list[int]:
        return [position[id(target)] for target in edges(nodes[at]) if id(target) in position]

    reaches = [set(reach(targets(at), targets, len(nodes))) for at in range(len(nodes))]
    found: list[list[T]] = []
    placed: set[int] = set()
    for at in range(len(nodes)):
        if at not in placed and at in reaches[at]:
            members = [other for other in sorted(reaches[at]) if at in reaches[other]]
            placed.update(members)
            found.append([nodes[other] for other in members])
    return found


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
    process = process_scope(context, manifest).process
    pointers = {child(step.pointer, "uses") for step in process.steps if step.kind == "subprocess"}
    return [call for call in calls(context, manifest) if call.pointer in pointers]


def _ends_without(graph: Graph, blocked: set[Step]) -> bool:
    """Return whether an end step of ``graph`` is reachable from its start, avoiding ``blocked``."""
    start = graph.steps.get(graph.start)
    open_steps = [step for step in graph.steps.values() if step not in blocked]

    def after(step: Step) -> list[Step]:
        return [target for target, _ in graph.edges(step) if target in open_steps]

    found = reach([start] if start in open_steps else [], after, len(open_steps))
    return any(step.kind == "end" for step in found)


def _can_end(context: Context, manifest: Manifest, cycle: list[Manifest]) -> bool:
    """Return whether ``manifest`` can end without calling a process of ``cycle``."""
    on_cycle = {id(member) for member in cycle}
    process = process_scope(context, manifest).process
    blocked = {
        step
        for step in process.graphs[0].steps.values()
        for call in _subprocess_calls(context, manifest)
        if call.pointer == child(step.pointer, "uses") and id(call.callee) in on_cycle
    }
    return _ends_without(process.graphs[0], blocked)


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
