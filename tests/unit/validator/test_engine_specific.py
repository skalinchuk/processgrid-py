"""The codes that depend on the engine, which no conformance case can reach.

``PGV022`` is a limit of the engine's own resources; ``PGV042``, ``PGV091`` and ``PGV095`` depend on
the context **N**, what the engine supports, which a world gives as an ``Engine``. Without **N**
those three are not checked.
"""

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal

from tests.unit.validator.kinds_worlds import (
    SCHEMAS,
    agent,
    code,
    connection,
    context_of,
    model_connection,
    prompt,
    world,
)
from tests.unit.validator.test_scope import process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.validator import Engine, discover, validate
from processgrid.core.validator.checked import record
from processgrid.core.validator.rules import agents, connections, skills

PYTHON_ONLY = Engine(runtimes=frozenset({"python"}))


def check(
    codes: tuple[str, ...], manifests: Mapping[str, JsonValue], engine: Engine | None
) -> list[Diagnostic]:
    """Return what the rules of ``codes`` report for ``manifests`` with the support ``engine``."""
    given = replace(world(manifests), engine=engine)
    found = validate(given, SCHEMAS, [r for r in discover() if r.code in codes])
    assert not [d for d in found if d.code.startswith("PGS")], found
    return found


def where(found: list[Diagnostic]) -> list[tuple[str, str | None, str]]:
    return [(d.code, d.source, d.pointer) for d in found]


def said(found: list[Diagnostic]) -> list[tuple[str, str | None]]:
    return [(d.message, d.fix.description if d.fix else None) for d in found]


# --- PGV022 ----------------------------------------------------------------------------------


def test_an_edge_with_a_number_too_large_to_compare_is_not_decided() -> None:
    bounded = skill("weigh", record({"grams": {"type": "number", "maximum": 5}}), record({}))
    step: JsonObject = {"kind": "skill", "uses": "weigh@^1", "next": "done"}
    done: JsonObject = {"kind": "end", "output": {}}
    body: JsonObject = {
        "input": {"type": "object", "additionalProperties": False},
        "output": {"type": "object", "additionalProperties": False},
        "start": "first",
        "steps": {"first": {**step, "with": {"grams": Decimal("1e1001")}}, "done": done},
    }
    manifests: dict[str, JsonValue] = {"p.yaml": process(body), "s.yaml": bounded}
    found = check(("PGV021", "PGV022"), manifests, None)
    assert where(found) == [("PGV022", "p.yaml", "/spec/steps/first/with")]
    assert said(found) == [
        (
            "The engine could not decide whether the value is assignable to the input of"
            " 'weigh@^1'.",
            "Simplify the patterns of the two types.",
        )
    ]
    # The largest number compared exactly is decided: it is not assignable to the bound.
    body["steps"] = {"first": {**step, "with": {"grams": Decimal("1e1000")}}, "done": done}
    within = check(("PGV021", "PGV022"), {**manifests, "p.yaml": process(body)}, None)
    assert [d.code for d in within] == ["PGV021"]


# --- PGV042 ----------------------------------------------------------------------------------


def test_a_model_provider_the_engine_does_not_recognise_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "c.yaml": model_connection(),
        "d.yaml": connection("store", "lab/store", configuration={"provider": "example"}),
    }
    known = Engine(providers=frozenset({"example", "local-server"}))
    assert check(("PGV042",), manifests, known) == []
    found = check(("PGV042",), manifests, Engine(providers=frozenset({"local-server", "other"})))
    assert where(found) == [("PGV042", "c.yaml", "/spec/configuration/provider")]
    assert said(found) == [
        (
            "The provider 'example' is not known to this engine.",
            "Use a provider the engine knows: local-server, other.",
        )
    ]
    assert said(check(("PGV042",), manifests, Engine()))[0][1] == (
        "Use a provider the engine knows: none."
    )


def test_a_provider_is_checked_only_with_the_engine_and_a_provider_to_check() -> None:
    manifests: dict[str, JsonValue] = {"c.yaml": model_connection()}
    assert check(("PGV042",), manifests, None) == []
    found = list(connections.provider_unknown(context_of(manifests)))
    assert found == []
    # A provider that is not a string breaks the configuration's schema (PGV038), not this rule.
    wrong = connection("bench-model", "model-provider", configuration={"provider": 3, "model": "m"})
    assert check(("PGV042",), {"c.yaml": wrong}, Engine()) == []


# --- PGV091 ----------------------------------------------------------------------------------


def test_a_runtime_the_engine_does_not_support_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": code("in-python"),
        "b.yaml": code("in-java", runtime="java", function="lab.Run.run"),
        "c.yaml": prompt("ask"),
    }
    found = check(("PGV091",), manifests, PYTHON_ONLY)
    assert where(found) == [("PGV091", "b.yaml", "/spec/implementation/runtime")]
    assert said(found) == [
        (
            "This engine cannot run skills of the runtime 'java'.",
            "Run the skill on an engine that supports 'java', or call it remotely.",
        )
    ]
    every = Engine(runtimes=frozenset({"python", "java"}))
    assert check(("PGV091",), manifests, every) == []
    assert [d.source for d in check(("PGV091",), manifests, Engine())] == ["a.yaml", "b.yaml"]


def test_a_runtime_is_not_checked_without_the_engine() -> None:
    manifests: dict[str, JsonValue] = {"b.yaml": code("in-java", runtime="java", function="a.B.c")}
    assert check(("PGV091",), manifests, None) == []
    assert list(skills.runtime_unsupported(context_of(manifests))) == []


# --- PGV095 ----------------------------------------------------------------------------------


def _budget(currency: str) -> JsonObject:
    return {"cost": {"amount": 150, "currency": currency}}


def test_a_currency_the_engine_cannot_account_in_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": agent("in-euros", budget=_budget("EUR")),
        "b.yaml": agent("in-yen", budget=_budget("JPY")),
        "c.yaml": agent("in-tokens", budget={"tokens": 1000}),
        "d.yaml": agent("unbounded"),
    }
    euros = Engine(currencies=frozenset({"EUR", "USD"}))
    found = check(("PGV095",), manifests, euros)
    assert where(found) == [("PGV095", "b.yaml", "/spec/policy/budget/cost/currency")]
    assert said(found) == [
        (
            "This engine cannot account cost in JPY.",
            "Give the budget in a currency the engine accounts in: EUR, USD.",
        )
    ]
    none = check(("PGV095",), manifests, Engine())
    assert [d.source for d in none] == ["a.yaml", "b.yaml"]
    assert said(none)[0][1] == "Give the budget in a currency the engine accounts in: none."


def test_a_currency_is_not_checked_without_the_engine() -> None:
    manifests: dict[str, JsonValue] = {"b.yaml": agent("in-yen", budget=_budget("JPY"))}
    assert check(("PGV095",), manifests, None) == []
    assert list(agents.currency_unsupported(context_of(manifests))) == []
