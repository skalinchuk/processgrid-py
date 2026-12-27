"""The observation of a run, derived from its history."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.steps.test_agent import model, rejected, respond, thinking

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.budgets import Money
from processgrid.core.evaluation.observations import observe

COST = Money(3, "EUR")


def event(kind: str, time: str = "2026-03-02T09:00:00Z", **members: JsonValue) -> JsonObject:
    return {"type": kind, "time": time, **members}


AGENT_RUN: list[JsonObject] = [
    event("run.started"),
    event("step.scheduled", activation="read#1"),
    event("agent.model-call-completed", usage={"inputTokens": 300, "outputTokens": 20}),
    event(
        "agent.tool-call-requested",
        activation="read#1",
        turn=1,
        index=0,
        skill={"name": "lookup", "version": "1.0.0"},
        arguments={"vial": "V-1"},
    ),
    event("agent.tool-call-completed", activation="read#1", turn=1, index=0, output={"l": 1}),
    event(
        "agent.tool-call-requested",
        activation="read#1",
        turn=1,
        index=1,
        skill={"name": "lookup", "version": "1.0.0"},
        arguments={"vial": "V-2"},
    ),
    event("agent.tool-call-failed", activation="read#1", turn=1, index=1, error={"type": "x"}),
    event("agent.model-call-completed", usage={"inputTokens": 350, "outputTokens": 8}),
    event("agent.model-call-failed", usage={"inputTokens": 1000, "outputTokens": 1000}),
    event("step.completed", activation="read#1", output={"ph": Decimal("6.5")}),
    event("run.completed", "2026-03-02T09:00:02.7499Z", output={"ph": Decimal("6.5")}),
]


def test_the_observation_of_a_completed_run() -> None:
    assert observe(AGENT_RUN, process=False, cost=COST) == {
        "output": {"ph": Decimal("6.5")},
        "path": [],
        "toolCalls": [
            {"skill": "lookup", "version": "1.0.0", "input": {"vial": "V-1"}, "output": {"l": 1}},
            {
                "skill": "lookup",
                "version": "1.0.0",
                "input": {"vial": "V-2"},
                "error": {"type": "x"},
            },
        ],
        "latency": 2749,
        "tokens": {"input": 650, "output": 28},
        "cost": {"amount": 3, "currency": "EUR"},
    }


def test_the_path_of_a_process_and_a_failed_run() -> None:
    history = [
        event("run.started", "2026-03-02T09:00:00.5Z"),
        event("step.completed", activation="read#1"),
        event("step.failed", activation="map#1[0]/check#2"),
        event("agent.model-call-completed", usage={"inputTokens": 0, "outputTokens": 0}),
        event("run.failed", "2026-03-02T09:00:01Z", error={"type": "timeout"}),
    ]
    assert observe(history, process=True, cost=COST) == {
        "error": {"type": "timeout"},
        "path": ["read", "check"],
        "toolCalls": [],
        "latency": 500,
        "tokens": {"input": 0, "output": 0},
        "cost": {"amount": 3, "currency": "EUR"},
    }


def test_an_integral_decimal_is_a_count_of_tokens() -> None:
    history = [
        event("run.started"),
        event(
            "agent.model-call-completed",
            usage={"inputTokens": Decimal("300.0"), "outputTokens": Decimal("2E+1")},
        ),
        event("agent.model-call-completed", usage={"inputTokens": 1, "outputTokens": 0}),
        event("run.completed", output={}),
    ]
    found = observe(history, process=False, cost=COST)
    assert found["tokens"] == {"input": 301, "output": 20}


@pytest.mark.parametrize(
    "usage",
    [
        {"inputTokens": Decimal("300.5"), "outputTokens": 0},
        {"inputTokens": 0, "outputTokens": -1},
        {"inputTokens": True, "outputTokens": 0},
        {"inputTokens": 0, "outputTokens": "3"},
        {"inputTokens": 0},
        None,
    ],
)
def test_a_usage_that_gives_no_count_is_an_error(usage: JsonValue) -> None:
    history = [
        event("run.started"),
        event("agent.model-call-completed", usage=usage),
        event("run.completed", output={}),
    ]
    with pytest.raises(
        ValueError, match=r"^the usage \w+Tokens .* of a model call is not a count$"
    ):
        observe(history, process=False, cost=COST)


def test_the_error_names_the_usage_that_is_not_a_count() -> None:
    usage: JsonValue = {"inputTokens": 3, "outputTokens": Decimal("2.5")}
    history = [
        event("run.started"),
        event("agent.model-call-completed", usage=usage),
        event("run.completed", output={}),
    ]
    whole = r"^the usage outputTokens Decimal\('2\.5'\) of a model call is not a count$"
    with pytest.raises(ValueError, match=whole):
        observe(history, process=False, cost=COST)


def test_a_history_must_begin_and_end_a_run() -> None:
    whole = r"^a history begins with run\.started and ends with its final event$"
    with pytest.raises(ValueError, match=whole):
        observe([event("run.completed")], process=False, cost=COST)
    with pytest.raises(ValueError, match=r"begins with run\.started"):
        observe([event("step.completed"), event("run.completed")], process=False, cost=COST)
    with pytest.raises(ValueError, match=r"ends with 'step\.completed'"):
        observe([event("run.started"), event("step.completed")], process=False, cost=COST)


def test_a_result_of_a_tool_call_needs_its_request() -> None:
    history = [
        event("run.started"),
        event("agent.tool-call-completed", activation="a#1", turn=1, index=0, output={}),
        event("run.completed", output={}),
    ]
    with pytest.raises(ValueError, match="no request"):
        observe(history, process=False, cost=COST)


def test_a_tool_call_is_told_apart_by_its_activation_turn_and_index() -> None:
    skill: JsonObject = {"name": "lookup", "version": "1.0.0"}
    calls = [("a#1", 1, 0), ("b#1", 1, 0), ("a#1", 2, 0), ("a#1", 1, 1)]
    requested = [
        event("agent.tool-call-requested", activation=a, turn=t, index=i, skill=skill, arguments=n)
        for n, (a, t, i) in enumerate(calls)
    ]
    ended = [
        event("agent.tool-call-completed", activation=a, turn=t, index=i, output={})
        for a, t, i in calls
    ]
    history = [event("run.started"), *requested, *ended, event("run.completed", output={})]
    found = observe(history, process=False, cost=COST)["toolCalls"]
    assert isinstance(found, list)
    assert [call["input"] for call in found if isinstance(call, dict)] == [0, 1, 2, 3]


def test_a_rejected_tool_call_is_no_tool_call() -> None:
    # Only a dispatched call counts: a failure without a request is a call that was not made.
    history = [
        event("run.started"),
        event("agent.tool-call-failed", activation="a#1", turn=1, index=0, error={"type": "x"}),
        *AGENT_RUN[1:],
    ]
    assert observe(history, process=False, cost=COST) == observe(
        AGENT_RUN, process=False, cost=COST
    )


def test_a_rejection_does_not_take_the_place_of_a_later_call() -> None:
    skill: JsonObject = {"name": "lookup", "version": "1.0.0"}
    history = [
        event("run.started"),
        event(
            "agent.tool-call-failed",
            activation="a#1",
            turn=1,
            index=0,
            error={"type": "input-invalid"},
        ),
        event("agent.tool-call-requested", activation="a#1", turn=2, index=0, skill=skill),
        event("agent.tool-call-completed", activation="a#1", turn=2, index=0, output=5),
        event("run.completed", output={}),
    ]
    assert observe(history, process=False, cost=COST)["toolCalls"] == [
        {"skill": "lookup", "version": "1.0.0", "input": None, "output": 5}
    ]


def test_an_agent_that_completes_after_a_rejected_call_is_observed() -> None:
    run = thinking()
    run.start()
    bad: list[JsonValue] = [{"name": "look", "arguments": {"bad": 1}}]
    assert respond(run, toolCalls=bad) == [rejected(1, 0, "input-invalid"), model(2)]
    respond(run, 2, output=7)
    history = run.history
    assert history[-1]["type"] == "run.completed"
    found = observe(history, process=True, cost=COST)
    assert found["toolCalls"] == []
    assert found["path"] == ["think", "done"]
    assert found["output"] == 1
