"""What an agent step reads of its agent."""

import pytest
from tests.unit.interpreter.runs import Run, manifest, pin, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.agents import Agent
from processgrid.core.interpreter.events import model_json


def agent(**policy: JsonValue) -> Agent:
    think: JsonObject = {"kind": "agent", "uses": "think@^1", "next": "done"}
    run = Run(
        process({"think": think, "done": {"kind": "end", "output": 1}}),
        manifest("Agent", "think", {"policy": policy}),
        skill("look"),
        pins=[pin("think", kind="Agent"), pin("look")],
    )
    return Agent(run.program, run.program.callee(run.program.steps["think"]).manifest)


@pytest.mark.parametrize(("turn", "last", "refused"), [(1, False, False), (2, True, False)])
def test_a_turn_up_to_the_limit_is_allowed_i_agent_13(turn: int, last: bool, refused: bool) -> None:
    found = agent(maxTurns=2)
    assert found.is_last(turn) is last
    assert (found.refusal(turn, {}) is not None) is refused


def test_a_turn_beyond_the_limit_is_refused_before_the_budget_i_agent_13() -> None:
    refusal = agent(maxTurns=2, budget={"tokens": 0}).refusal(3, {})
    assert refusal is not None
    assert model_json(refusal) == {"type": "max-turns-exceeded"}


def test_an_agent_without_skills_and_guardrails_has_none() -> None:
    found = agent(maxTurns=1)
    assert found.tool("look") is None
    assert found.guardrail("input", 0) is None
