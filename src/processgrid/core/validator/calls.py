"""What a skill, an agent or a process calls, and what it has as a skill: its effects and needs.

Wherever a manifest calls a skill, a ``Skill``, an ``Agent`` or a ``Process`` may stand ("Agents and
processes as skills"), and each behaves as a skill:

- **Effects.** A skill has the effects it declares. An agent has ``model.invoke`` and every effect
  of its skills and guardrails; a process every effect of what its steps call, directly or through
  agents and processes (``effects_of``).
- **Connections.** A skill needs the connections of its ``connections``; an agent the model
  connection, of the type ``model-provider``, and what its skills and guardrails need; a process
  what its steps call need (``needs_of``). A composite skill needs its own connections only: those
  of its elements are bound by the elements, to its own.

A reference that does not resolve contributes nothing ("How the rules are applied"); a result that
misses what such a reference would add says so with ``complete``. A cycle of calls, which
``PGV036`` reports, adds nothing more once it comes back to where it started.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from processgrid.core.validator.context import Context
from processgrid.core.validator.extensions import MODEL_INVOKE, MODEL_PROVIDER
from processgrid.core.validator.resolve import Manifest, Resolved
from processgrid.core.validator.values import items, member, spec_of

CALLING_KINDS = frozenset({"Skill", "Agent", "Process"})
"""The kinds whose every reference is a call."""


def calls(context: Context, manifest: Manifest) -> tuple[Manifest | None, ...]:
    """Return what each call ``manifest`` makes names, in document order; none for another kind.

    A call whose reference does not resolve names ``None``.
    """
    if manifest.kind not in CALLING_KINDS:
        return ()
    found: list[Manifest | None] = []
    for reference in context.references(manifest):
        resolution = context.resolve(manifest, reference)
        found.append(resolution.manifest if isinstance(resolution, Resolved) else None)
    return tuple(found)


@dataclass(frozen=True, slots=True)
class Effects:
    """The effects of a manifest as a skill, and whether every call it makes resolved."""

    effects: frozenset[str]
    complete: bool


def declared_effects(manifest: Manifest) -> list[str]:
    """Return the effects a skill declares, in order."""
    return [str(effect) for effect in items(spec_of(manifest), "effects")]


def _effects(context: Context, manifest: Manifest, seen: frozenset[str]) -> Effects:
    if manifest.kind == "Skill":
        return Effects(frozenset(declared_effects(manifest)), complete=True)
    found = {MODEL_INVOKE} if manifest.kind == "Agent" else set[str]()
    complete = True
    for callee in calls(context, manifest):
        if callee is None:
            complete = False
        elif callee.source not in seen:
            effects = _effects(context, callee, seen | {callee.source})
            found |= effects.effects
            complete = complete and effects.complete
    return Effects(frozenset(found), complete)


def effects_of(context: Context, manifest: Manifest) -> Effects:
    """Return the effects ``manifest`` has as a skill (see the module)."""
    key = (effects_of, manifest.source)
    return context.memo(key, lambda: _effects(context, manifest, frozenset({manifest.source})))


@dataclass(frozen=True, slots=True)
class Need:
    """A connection needed: its local name, its type and the manifest that needs it."""

    name: str
    type: str
    manifest: Manifest


@dataclass(frozen=True, slots=True)
class Needs:
    """The connections a manifest needs as a skill, and whether every call it makes resolved."""

    needs: tuple[Need, ...]
    complete: bool

    def names(self) -> list[str]:
        """Return the local names needed, each once, in order."""
        return list(dict.fromkeys(need.name for need in self.needs))


def own_needs(manifest: Manifest) -> list[Need]:
    """Return the connections ``manifest`` itself names: a skill's, or an agent's model."""
    spec = spec_of(manifest)
    if manifest.kind == "Agent":
        # The schema requires the connection of the model of an agent.
        return [Need(str(member(spec, "model")["connection"]), MODEL_PROVIDER, manifest)]
    connections = member(spec, "connections")
    return [Need(name, str(kind), manifest) for name, kind in connections.items()]


def _needs(context: Context, manifest: Manifest, seen: frozenset[str]) -> Needs:
    found = own_needs(manifest)
    if manifest.kind == "Skill":
        return Needs(tuple(found), complete=True)
    complete = True
    for callee in calls(context, manifest):
        if callee is None:
            complete = False
        elif callee.source not in seen:
            needs = _needs(context, callee, seen | {callee.source})
            found += needs.needs
            complete = complete and needs.complete
    return Needs(tuple(found), complete)


def needs_of(context: Context, manifest: Manifest) -> Needs:
    """Return the connections ``manifest`` needs as a skill (see the module)."""
    key = (needs_of, manifest.source)
    return context.memo(key, lambda: _needs(context, manifest, frozenset({manifest.source})))


def reachable_skills(context: Context, manifest: Manifest) -> Iterator[Manifest]:
    """Yield every skill ``manifest`` can invoke, through agents, composite skills and processes.

    ``manifest`` itself is the first when it is a skill; each skill comes once, in the order in
    which the calls are written, depth first.
    """
    seen: set[str] = set()
    waiting = [manifest]
    while waiting:
        current = waiting.pop()
        if current.source in seen:
            continue
        seen.add(current.source)  # pragma: no mutate - a mutant loops for ever on a cycle
        if current.kind == "Skill":
            yield current
        callees = [callee for callee in calls(context, current) if callee is not None]
        waiting += reversed(callees)
