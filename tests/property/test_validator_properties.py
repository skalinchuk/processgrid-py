"""Laws of static validation: ``validate`` never raises, and it is deterministic.

The worlds are drawn by ``tests.property.worlds``: documents of arbitrary JSON values (and of
bytes), and manifests of every kind drawn from the specification's schemas, often wrong (missing
references, cycles, values of another type, expressions with errors), with or without the files
of their packages, an environment, a registry, the time and what the engine supports. For every
world, ``validate`` returns diagnostics without raising; it returns the same diagnostics in the
same order when it is given the same world again, rebuilt from copies of its data; and it returns
them for the same documents and files given in another order.

Diagnostics are compared by their ``repr``, so that a number written ``1`` and one written ``1.0``
differ and every field of a diagnostic counts.

Two worlds once made ``validate`` raise, both through the rule ``PGV099`` (a ``once`` schedule
whose time has passed), when it read the time of a schedule with ``datetime``: a time in the year
0000, which the schedule's schema admits and ``datetime`` cannot hold, and the leap second
``9999-12-31T23:59:60Z``, the instant after the last that ``datetime`` holds. Each is kept as an
explicit example.

Three seeded rules show that the properties catch what they are about: a rule that raises on a
world of two manifests, one whose findings change from one validation to the next, and one whose
findings name the manifest given first. The worlds reach the rules that need what the engine
supports: each of them reports on some world drawn.

Each property runs on the examples of the active Hypothesis profile; ``scripts/verify.sh
property`` runs the profile "verify" of ``tests/property/conftest.py``, 2,000 examples of each.
"""

import copy
import itertools
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from hypothesis import Phase, currently_in_test_context, event, example, find, given, settings
from hypothesis import strategies as st
from tests.property.worlds import json_worlds, worlds

from processgrid import _spec
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.documents import Parsed
from processgrid.core.validator import (
    Context,
    Document,
    Finding,
    RegisteredVersion,
    Registry,
    Rule,
    World,
    discover,
    validate,
)

if TYPE_CHECKING:
    from processgrid.core._json import JsonValue

API = "processgrid/v1alpha1"


def _once_at(at: str) -> World:
    """Return the world of one ``once`` trigger at ``at``, checked at a time of 2026."""
    trigger: JsonValue = {
        "apiVersion": API,
        "kind": "Trigger",
        "metadata": {"name": "intake"},
        "spec": {
            "type": "schedule",
            "schedule": {"type": "once", "at": at},
            "target": {"process": "intake@^1.0"},
        },
    }
    return World((Document("trigger.yaml", Parsed(trigger)),), now=datetime(2026, 1, 1, tzinfo=UTC))


def _diagnostics(world: World, rules: Iterable[Rule] | None = None) -> list[str]:
    found = validate(world, _spec.schema_set(), rules)
    assert all(isinstance(diagnostic, Diagnostic) for diagnostic in found)
    beyond = any(diagnostic.code.startswith(("PGV", "PGX")) for diagnostic in found)
    if currently_in_test_context():
        event("a rule beyond reading and the schemas reported" if beyond else "no rule beyond them")
    return [repr(diagnostic) for diagnostic in found]


def _copied(world: World, order: list[int] | None = None) -> World:
    """Return ``world`` rebuilt from copies of its data.

    Given an ``order``, the documents are taken in that order and the files in reverse.
    """
    shuffled = order is not None
    order = list(range(len(world.documents))) if order is None else order
    documents = tuple(
        Document(
            world.documents[index].name,
            Parsed(copy.deepcopy(content.value))
            if isinstance(content := world.documents[index].content, Parsed)
            else bytes(content),
        )
        for index in order
    )
    files = None
    if world.files is not None:
        names = list(world.files)
        ranked = names[::-1] if shuffled else names
        files = {name: world.files[name] for name in ranked}
    registry = None
    if world.registry is not None:
        registry = Registry(
            tuple(
                RegisteredVersion(copy.deepcopy(version.manifest), version.state)
                for version in world.registry.versions
            ),
            world.registry.transition,
        )
    return World(documents, files, world.environment, registry, world.now, world.engine)


@given(json_worlds())
def test_validate_never_raises_on_documents_of_any_json_value(world: World) -> None:
    assert _diagnostics(world) == _diagnostics(_copied(world))


@given(worlds())
@example(_once_at("0000-01-01T00:00:00Z"))
@example(_once_at("9999-12-31T23:59:60Z"))
def test_validate_never_raises_on_manifests_of_every_kind(world: World) -> None:
    assert _diagnostics(world) == _diagnostics(_copied(world))


@given(
    st.one_of(worlds(), json_worlds()).flatmap(
        lambda world: st.tuples(st.just(world), st.permutations(range(len(world.documents))))
    )
)
def test_validate_does_not_depend_on_the_order_of_documents(
    world_and_order: tuple[World, list[int]],
) -> None:
    world, order = world_and_order
    assert _diagnostics(world) == _diagnostics(_copied(world, list(order)))


# --- the properties catch a validator that breaks them --------------------------------------------

SEEDED = settings(max_examples=500, database=None)


def _seeded(check: Callable[[Context], Iterator[Finding]]) -> list[Rule]:
    return [Rule("PGV999", frozenset(), "error", check)]


def _breaks(world: World, rules: list[Rule], order: bool = False) -> bool:
    """Whether ``world`` breaks a property with ``rules``: raises, or answers differently."""
    reordered = list(range(len(world.documents)))[::-1] if order else None
    try:
        return _diagnostics(world, rules) != _diagnostics(_copied(world, reordered), rules)
    except ZeroDivisionError:
        return True


def test_the_properties_catch_a_rule_that_raises() -> None:
    def raising(context: Context) -> Iterator[Finding]:
        yield from ()
        if len(context.manifests) > 1:
            raise ZeroDivisionError

    world = find(worlds(), lambda w: _breaks(w, _seeded(raising)), settings=SEEDED)
    assert len(world.documents) > 1


def test_the_properties_catch_a_rule_that_answers_differently_each_time() -> None:
    calls = itertools.count()

    def counting(context: Context) -> Iterator[Finding]:
        for manifest in context.manifests:
            yield Finding(source=manifest.source, pointer="", message=f"Call {next(calls)}.")

    world = find(worlds(), lambda w: _breaks(w, _seeded(counting)), settings=SEEDED)
    assert world.documents


def test_the_properties_catch_a_rule_that_depends_on_the_order_of_documents() -> None:
    # The manifests of the context are in the order of their names; the world keeps its own.
    def first(context: Context) -> Iterator[Finding]:
        given_first = context.world.documents[0].name
        for manifest in context.manifests:
            yield Finding(source=manifest.source, pointer="", message=f"{given_first}.")

    rules = _seeded(first)
    world = find(worlds(), lambda w: _breaks(w, rules, order=True), settings=SEEDED)
    # The same world in its own order gives the same diagnostics: only the order breaks it.
    assert not _breaks(world, rules)


REACHED = settings(max_examples=3000, database=None, phases=[Phase.generate])
"""For a search of a world that reaches a rule: without shrinking, since any such world will do.

A skill with a code implementation the schema accepts is drawn in about one world of a hundred,
so the search stops early, and 3,000 worlds make a miss vanishingly unlikely.
"""


@pytest.mark.parametrize("code", ["PGV042", "PGV091", "PGV095"])
def test_the_worlds_reach_the_rules_of_what_the_engine_supports(code: str) -> None:
    rules = [registered for registered in discover() if registered.code == code]
    assert [registered.needs for registered in rules] == [frozenset({"engine"})]

    def reported(world: World) -> bool:
        # Without an engine the rule is not checked: that world is passed over without validating.
        return world.engine is not None and any(code in text for text in _diagnostics(world, rules))

    world = find(worlds(), reported, settings=REACHED)
    assert world.engine is not None
    # The copy keeps the engine: the same world without it reports nothing of the rule.
    assert _diagnostics(_copied(world), rules) == _diagnostics(world, rules)
    without = replace(world, engine=None)
    assert not any(code in text for text in _diagnostics(without, rules))
