"""The rules of the ``agent`` step."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, graph, manifest, pin, process, skill, uses

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Kinds
from processgrid.core.interpreter.steps.agent import AgentStep
from processgrid.core.interpreter.steps.parallel import Parallel
from processgrid.core.interpreter.steps.wait import Wait

THINKING: Kinds = KINDS.replacing(AgentStep(), Wait(), Parallel())
A = "think#1"
KEY = "run-1/think#1"
QUESTION: JsonObject = {
    "type": "object",
    "properties": {"q": {"type": "string"}},
    "required": ["q"],
    "additionalProperties": False,
}
DATA: JsonObject = {"q": "Which shelf?"}
ANSWER: JsonObject = {"type": "integer"}
TIMER = command("start-timer", timer=f"{A}/timeout", duration=60_000)


def having(name: str, *effects: str) -> JsonObject:
    """Return the skill ``name``, which takes a question and has ``effects``."""
    value = skill(name, input_type=QUESTION)
    spec = value["spec"]
    assert isinstance(spec, dict)
    return {**value, "spec": {**spec, "effects": list[JsonValue](effects)}}


SKILLS: dict[str, JsonObject] = {
    "look": having("look", "database.read"),
    "send": having("send", "message.send", "network.write", "database.read"),
    # An agent as a skill has the effects of what it calls.
    "helper": manifest(
        "Agent",
        "helper",
        {
            "input": QUESTION,
            "output": ANSWER,
            "skills": ["send@^1"],
            "policy": {"maxTurns": 1},
        },
    ),
    "screen": having("screen"),
    "vet": having("vet", "message.send"),
    "grade": having("grade"),
}
PINS: dict[str, JsonObject] = {
    name: pin(name, kind=str(value["kind"])) for name, value in SKILLS.items()
}


def guards(*names: str, check: str = "input") -> list[JsonValue]:
    return [{"uses": f"{name}@^1", "check": check} for name in names]


def thinking(step: JsonObject | None = None, /, data: JsonValue = None, **policy: JsonValue) -> Run:
    """Return a run of an agent that may call ``look``, ``send`` and ``helper``.

    ``step`` adds to the step, and ``policy`` to the policy, which allows three turns.
    """
    agent: JsonObject = {
        "input": QUESTION,
        "output": ANSWER,
        "skills": ["look@^1", "send@^1", "helper@^1"],
        "policy": {"maxTurns": 3, **policy},
    }
    think: JsonObject = {
        "kind": "agent",
        "uses": "think@^1",
        "with": {"q": "${ input.q }"},
        "next": "done",
        "onError": "rest",
        **(step or {}),
    }
    rest: JsonObject = {
        "kind": "wait",
        "until": {"type": "signal", "signal": "never"},
        "next": "done",
    }
    steps: JsonObject = {"think": think, "rest": rest, "done": {"kind": "end", "output": 1}}
    return Run(
        process(steps, input_type=QUESTION),
        manifest("Agent", "think", agent),
        *SKILLS.values(),
        pins=[pin("think", kind="Agent"), *PINS.values()],
        data=DATA if data is None else data,
        kinds=THINKING,
    )


def scheduled(**members: JsonValue) -> JsonObject:
    given: JsonObject = {"kind": "agent", "uses": uses(pin("think", kind="Agent")), "input": DATA}
    return command("schedule-step", activation=A, attempt=1, **{**given, **members})


def model(turn: int, attempt: int = 1) -> JsonObject:
    key = f"{KEY}/model-{turn}"
    return command("call-model", activation=A, turn=turn, attempt=attempt, idempotencyKey=key)


def tool(turn: int, index: int, name: str = "look", arguments: JsonValue = None) -> JsonObject:
    return command(
        "call-tool",
        activation=A,
        turn=turn,
        index=index,
        skill=uses(PINS[name]),
        arguments=DATA if arguments is None else arguments,
        idempotencyKey=f"{KEY}/tool-{turn}.{index}",
    )


def rejected(turn: int, index: int, error: str) -> JsonObject:
    return command("reject-tool-call", activation=A, turn=turn, index=index, error={"type": error})


def approval(name: str, effects: list[JsonValue], **about: JsonValue) -> JsonObject:
    given: JsonObject = {"skill": uses(PINS[name]), "effects": effects, "arguments": DATA}
    return command("request-approval", activation=A, **{**given, **about})


def guardrail(
    name: str, index: int = 0, value: JsonValue = None, check: str = "input"
) -> JsonObject:
    return command(
        "call-guardrail",
        activation=A,
        guardrail={"check": check, "index": index},
        skill=uses(PINS[name]),
        value=DATA if value is None else value,
        idempotencyKey=f"{KEY}/guardrail-{check}-{index}",
    )


def completed(output: JsonValue) -> JsonObject:
    return command("complete-step", activation=A, attempt=1, output=output)


def failed(error_type: str, **members: JsonValue) -> list[JsonObject]:
    """Return the failure of the step, which ``onError`` routes."""
    return [
        command("fail-step", activation=A, attempt=1, error={"type": error_type, **members}),
        command("schedule-step", activation="rest#1", attempt=1, kind="wait"),
    ]


def respond(
    run: Run, turn: int = 1, attempt: int = 1, usage: JsonObject | None = None, **what: JsonValue
) -> list[JsonObject]:
    """Send a response of the model, with ``output`` or ``toolCalls``."""
    spent: JsonObject = {"inputTokens": 10, "outputTokens": 5} if usage is None else usage
    about: JsonObject = {"activation": A, "turn": turn, "attempt": attempt, "usage": spent}
    return run.send("agent.model-call-completed", **{**about, **what})


def ask(run: Run, *names: str, turn: int = 1) -> list[JsonObject]:
    """Send a response that calls the tools ``names``."""
    calls: list[JsonValue] = [{"name": name, "arguments": DATA} for name in names]
    return respond(run, turn, toolCalls=calls)


def returned(run: Run, turn: int, index: int) -> list[JsonObject]:
    about: JsonObject = {"activation": A, "turn": turn, "index": index}
    return run.send("agent.tool-call-completed", **about, output=1)


def decided(run: Run, decision: str, **about: JsonValue) -> list[JsonObject]:
    return run.send(f"agent.approval-{decision}", activation=A, by="user:kim", **about)


def judged(run: Run, index: int, verdict: JsonObject, check: str = "input") -> list[JsonObject]:
    about: JsonObject = {"check": check, "index": index}
    return run.send("agent.guardrail-completed", activation=A, guardrail=about, verdict=verdict)


def broke(
    run: Run, turn: int = 1, attempt: int = 1, error: str = "unavailable"
) -> list[JsonObject]:
    about: JsonObject = {"activation": A, "turn": turn, "attempt": attempt}
    return run.send("agent.model-call-failed", **about, error={"type": error, "message": "Gone."})


SENDING: list[JsonValue] = [{"effect": "network.write"}, {"effect": "message.send"}]
"""Approvals for two of the three effects of ``send``, not in the order of their names."""
SENT: list[JsonValue] = ["message.send", "network.write"]


# --- entry ---------------------------------------------------------------------------------------


def test_the_entry_begins_the_first_turn_i_agent_1() -> None:
    assert thinking().start() == [scheduled(), model(1)]
    assert thinking({"timeout": "1m"}).start() == [scheduled(), TIMER, model(1)]


def test_the_entry_calls_the_first_input_guardrail_i_agent_1() -> None:
    run = thinking({"timeout": "1m"}, guardrails=guards("screen", "vet"))
    assert run.start() == [scheduled(), TIMER, guardrail("screen")]
    # A guardrail of the output is none of the input.
    run = thinking(guardrails=guards("screen", check="output"))
    assert run.start() == [scheduled(), model(1)]


def test_an_input_that_is_not_valid_fails_the_entry_i_agent_1() -> None:
    policy: JsonObject = {"guardrails": guards("screen")}
    found = thinking({"timeout": "1m", "with": {"p": 1}}, **policy).start()
    assert found == [scheduled(input={"p": 1}), *failed("input-invalid")]
    found = thinking({"timeout": "1m", "with": {"q": "${ string(1 / 0) }"}}, **policy).start()
    entry = scheduled()
    del entry["input"]
    assert found == [entry, *failed("expression-error", payload={"code": "PGX301"})]


@pytest.mark.parametrize("budget", [{"tokens": 0}, {"cost": {"amount": 0, "currency": "EUR"}}])
def test_a_budget_of_nothing_fails_the_entry_without_a_timer_i_enter_3(budget: JsonObject) -> None:
    run = thinking({"timeout": "1m"}, budget=budget)
    assert run.start() == [scheduled(), *failed("budget-exceeded")]
    # The guardrails of the input come before the first model call, and so before the budget.
    run = thinking({"timeout": "1m"}, budget=budget, guardrails=guards("screen"))
    assert run.start() == [scheduled(), TIMER, guardrail("screen")]
    found = judged(run, 0, {"pass": True})
    assert found[0] == failed("budget-exceeded")[0]
    assert found[1] == command("cancel-timer", timer=f"{A}/timeout")


# --- the output ----------------------------------------------------------------------------------


def test_a_valid_output_completes_the_step_i_agent_3() -> None:
    run = thinking({"timeout": "1m"})
    run.start()
    found = respond(run, output=7)
    assert found[:2] == [completed(7), command("cancel-timer", timer=f"{A}/timeout")]
    assert found[-1] == command("complete-run", output=1)


@pytest.mark.parametrize("output", ["7", None, Decimal("7.5"), True])
def test_an_output_that_is_not_valid_is_a_failure_of_the_call_i_agent_3(output: JsonValue) -> None:
    run = thinking(guardrails=guards("grade", check="output"))
    run.start()
    assert respond(run, output=output) == failed("output-invalid")


def test_an_output_in_the_last_turn_completes_the_step_i_agent_3() -> None:
    run = thinking(maxTurns=1)
    run.start()
    assert respond(run, output=7)[0] == completed(7)


# --- tool calls ----------------------------------------------------------------------------------


def test_the_tool_calls_of_a_turn_are_answered_in_order_i_agent_4() -> None:
    run = thinking(approvals=SENDING)
    run.start()
    calls: list[JsonValue] = [
        {"name": "send", "arguments": DATA},
        {"name": "screen", "arguments": DATA},
        {"name": "look", "arguments": {"q": "Where?"}},
        # A call that needs an approval is rejected first when its arguments are not valid.
        {"name": "send", "arguments": {"q": 1}},
        {"name": "look", "arguments": None},
        {"name": "look@^1", "arguments": DATA},
    ]
    assert respond(run, toolCalls=calls) == [
        approval("send", SENT, turn=1, index=0),
        rejected(1, 1, "tool-not-allowed"),
        tool(1, 2, arguments={"q": "Where?"}),
        rejected(1, 3, "input-invalid"),
        rejected(1, 4, "input-invalid"),
        rejected(1, 5, "tool-not-allowed"),
    ]


def test_the_next_turn_begins_when_every_call_is_resolved_i_agent_9() -> None:
    run = thinking(approvals=SENDING)
    run.start()
    ask(run, "look", "send", "nothing", "look", "send")
    assert returned(run, 1, 3) == []
    assert decided(run, "denied", turn=1, index=1) == []
    error: JsonObject = {"type": "execution-failed"}
    about: JsonObject = {"activation": A, "turn": 1, "index": 0}
    assert run.send("agent.tool-call-failed", **about, error=error) == []
    # An approval that is granted makes the call; only its result resolves it.
    assert decided(run, "granted", turn=1, index=4) == [tool(1, 4, "send")]
    assert returned(run, 1, 4) == [model(2)]


@pytest.mark.parametrize("last", ["completed", "failed", "denied"])
def test_each_way_to_resolve_the_last_call_begins_the_next_turn_i_agent_8(last: str) -> None:
    run = thinking(approvals=SENDING)
    run.start()
    ask(run, "send" if last == "denied" else "look")
    about: JsonObject = {"turn": 1, "index": 0}
    if last == "denied":
        found = decided(run, "denied", **about, reason="No.")
    elif last == "failed":
        error: JsonObject = {"type": "timeout"}
        found = run.send("agent.tool-call-failed", activation=A, **about, error=error)
    else:
        found = returned(run, 1, 0)
    assert found == [model(2)]


def test_the_next_turn_begins_at_once_when_every_call_is_rejected_i_agent_3() -> None:
    run = thinking()
    run.start()
    assert ask(run, "nothing", "screen") == [
        rejected(1, 0, "tool-not-allowed"),
        rejected(1, 1, "tool-not-allowed"),
        model(2),
    ]


def test_the_calls_of_another_turn_do_not_count_i_agent_9() -> None:
    run = thinking()
    run.start()
    ask(run, "look", "look", "look")
    for index in (0, 1):
        assert returned(run, 1, index) == []
    assert returned(run, 1, 2) == [model(2)]
    assert ask(run, "look", "look", turn=2) == [tool(2, 0), tool(2, 1)]
    assert returned(run, 2, 1) == []
    assert returned(run, 2, 0) == [model(3)]


def test_tool_calls_in_the_last_turn_fail_the_step_i_agent_3() -> None:
    run = thinking(maxTurns=2)
    run.start()
    ask(run, "look")
    assert returned(run, 1, 0) == [model(2)]
    assert ask(run, "look", "nothing", turn=2) == failed("max-turns-exceeded")


def test_a_result_is_taken_once_i_agent_12() -> None:
    run = thinking(approvals=SENDING)
    run.start()
    ask(run, "look", "send", "nothing")
    returned(run, 1, 0)
    for index in (0, 1, 2):
        # It is known, waits for its approval, or was rejected.
        assert returned(run, 1, index) == []
    decided(run, "granted", turn=1, index=1)
    assert decided(run, "granted", turn=1, index=1) == []
    assert decided(run, "denied", turn=1, index=1) == []
    assert returned(run, 1, 1) == [model(2)]
    assert returned(run, 1, 1) == []
    assert respond(run, output=7) == []


# --- approvals -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "approvals", "effects"),
    [
        ("look", [], None),
        ("look", SENDING, None),
        ("look", [{"effect": "database.read"}], ["database.read"]),
        ("send", [{"effect": "secrets.read"}, {"effect": "network.write"}], ["network.write"]),
        ("send", SENDING, SENT),
        # An agent as a skill: what its own skills do, and the calls of its model.
        ("helper", SENDING, SENT),
        ("helper", [{"effect": "model.invoke"}], ["model.invoke"]),
    ],
)
def test_a_tool_is_called_at_once_only_without_an_effect_to_approve_i_agent_4(
    name: str, approvals: list[JsonValue], effects: list[JsonValue] | None
) -> None:
    run = thinking(approvals=approvals)
    run.start()
    if effects is None:
        assert ask(run, name) == [tool(1, 0, name)]
        return
    assert ask(run, name) == [approval(name, effects, turn=1, index=0)]
    # Nothing but the decision makes the call.
    assert returned(run, 1, 0) == []
    assert run.send("signal.received", name="go") == []
    assert decided(run, "granted", turn=1, index=1) == []
    assert decided(run, "granted", guardrail={"check": "input", "index": 0}) == []
    assert decided(run, "granted", turn=1, index=0) == [tool(1, 0, name)]


def test_every_turn_and_every_equal_call_needs_its_own_approval_i_agent_4() -> None:
    run = thinking(approvals=SENDING)
    run.start()
    first, second = (approval("send", SENT, turn=1, index=index) for index in (0, 1))
    assert ask(run, "send", "send") == [first, second]
    assert decided(run, "granted", turn=1, index=0) == [tool(1, 0, "send")]
    assert decided(run, "denied", turn=1, index=1) == []
    assert returned(run, 1, 0) == [model(2)]
    assert ask(run, "send", turn=2) == [approval("send", SENT, turn=2, index=0)]


def test_a_tool_asked_for_by_a_retried_call_needs_its_approval_i_agent_4() -> None:
    run = thinking({"retry": {"maxAttempts": 2}}, approvals=SENDING)
    run.start()
    respond(run, output="none")
    run.send("timer.fired", timer=f"{A}/model-1/retry-2")
    calls: list[JsonValue] = [{"name": "send", "arguments": DATA}]
    found = respond(run, attempt=2, toolCalls=calls)
    assert found == [approval("send", SENT, turn=1, index=0)]
    assert decided(run, "denied", turn=1, index=0) == [model(2)]


def test_an_approved_call_is_the_one_that_was_shown_i_agent_7() -> None:
    run = thinking(approvals=SENDING)
    run.start()
    shown: JsonObject = {"q": "Shown?"}
    calls: list[JsonValue] = [
        {"name": "look", "arguments": DATA},
        {"name": "helper", "arguments": shown},
    ]
    respond(run, toolCalls=calls)
    assert decided(run, "granted", turn=1, index=1) == [tool(1, 1, "helper", shown)]


# --- model calls that fail -----------------------------------------------------------------------


def retry(turn: int, attempt: int, wait: int) -> JsonObject:
    timer = f"{A}/model-{turn}/retry-{attempt}"
    return command(
        "schedule-retry", activation=A, attempt=attempt, turn=turn, delay=wait, timer=timer
    )


def test_a_failed_model_call_fails_a_step_without_a_retry_i_agent_5() -> None:
    run = thinking()
    run.start()
    assert broke(run) == failed("unavailable", message="Gone.")


def test_a_failed_model_call_is_made_again_i_agent_5_i_agent_6() -> None:
    backoff: JsonObject = {"delay": "2s", "multiplier": 3}
    run = thinking({"retry": {"maxAttempts": 3, "backoff": backoff}})
    run.start()
    assert broke(run) == [retry(1, 2, 2000)]
    assert run.send("timer.fired", timer=f"{A}/model-1/retry-2") == [model(1, 2)]
    assert respond(run, attempt=2, output="none") == [retry(1, 3, 6000)]
    assert run.send("timer.fired", timer=f"{A}/model-1/retry-3") == [model(1, 3)]
    ask_again: list[JsonValue] = [{"name": "nothing", "arguments": 1}]
    # The attempts are those of one turn.
    assert respond(run, attempt=3, toolCalls=ask_again)[-1] == model(2)
    assert broke(run, turn=2) == [retry(2, 2, 2000)]
    run.send("timer.fired", timer=f"{A}/model-2/retry-2")
    assert broke(run, turn=2, attempt=2) == [retry(2, 3, 6000)]
    run.send("timer.fired", timer=f"{A}/model-2/retry-3")
    assert broke(run, turn=2, attempt=3) == failed("unavailable", message="Gone.")


def test_only_the_listed_errors_are_retried_i_agent_5() -> None:
    policy: JsonObject = {"retry": {"maxAttempts": 2, "retryOn": ["output-invalid"]}}
    run = thinking(policy)
    run.start()
    assert respond(run, output="none") == [retry(1, 2, 0)]
    run = thinking(policy)
    run.start()
    assert broke(run) == failed("unavailable", message="Gone.")


def test_a_failed_tool_or_guardrail_is_not_retried_i_agent_16() -> None:
    again: JsonObject = {"retry": {"maxAttempts": 3}}
    run = thinking(again, guardrails=guards("screen", "vet"))
    run.start()
    error: JsonObject = {"type": "execution-failed", "message": "Broke.", "payload": None}
    about: JsonObject = {"check": "input", "index": 0}
    found = run.send("agent.guardrail-failed", activation=A, guardrail=about, error=error)
    assert found == failed("execution-failed", message="Broke.", payload=None)


# --- the budget ----------------------------------------------------------------------------------


def spent(tokens: tuple[int, int], cost: int | None = None) -> JsonObject:
    usage: JsonObject = {"inputTokens": tokens[0], "outputTokens": tokens[1]}
    return usage if cost is None else {**usage, "cost": {"amount": cost, "currency": "EUR"}}


@pytest.mark.parametrize(
    ("budget", "stops"),
    [
        ({}, False),
        ({"tokens": 31}, False),
        ({"tokens": 30}, True),
        ({"tokens": Decimal("30.0")}, True),
        ({"cost": {"amount": 8, "currency": "EUR"}}, False),
        ({"cost": {"amount": 7, "currency": "EUR"}}, True),
        ({"cost": {"amount": 7, "currency": "EUR"}, "tokens": 31}, True),
        ({"cost": {"amount": 8, "currency": "EUR"}, "tokens": 30}, True),
    ],
)
def test_the_budget_stops_the_next_model_call_i_agent_13(budget: JsonObject, stops: bool) -> None:
    run = thinking({"retry": {"maxAttempts": 2}}, budget=budget)
    run.start()
    # The usage of a call whose output was not valid counts too, and a failed call has none.
    assert respond(run, usage=spent((1, 2), 3), output="none") == [retry(1, 2, 0)]
    assert run.send("timer.fired", timer=f"{A}/model-1/retry-2") == [model(1, 2)]
    calls: list[JsonValue] = [{"name": "look", "arguments": DATA}]
    assert respond(run, attempt=2, usage=spent((7, 20), 4), toolCalls=calls) == [tool(1, 0)]
    assert returned(run, 1, 0) == (failed("budget-exceeded") if stops else [model(2)])


def test_the_budget_stops_a_retry_and_no_output_i_agent_13() -> None:
    run = thinking({"retry": {"maxAttempts": 2}}, budget={"tokens": 3})
    run.start()
    assert respond(run, usage=spent((1, 2)), output="none") == [retry(1, 2, 0)]
    assert run.send("timer.fired", timer=f"{A}/model-1/retry-2") == failed("budget-exceeded")
    run = thinking(budget={"tokens": 3})
    run.start()
    assert respond(run, usage=spent((100, 2)), output=7)[0] == completed(7)


def test_a_call_without_a_cost_costs_nothing_i_agent_13() -> None:
    run = thinking(budget={"cost": {"amount": 1, "currency": "EUR"}})
    run.start()
    assert ask(run, "nothing")[-1] == model(2)


# --- guardrails ----------------------------------------------------------------------------------


def mixed() -> list[JsonValue]:
    """Return guardrails of both checks, in an order that is not that of either."""
    return [
        *guards("grade", check="output"),
        *guards("screen"),
        *guards("screen", check="output"),
        *guards("vet", "grade"),
    ]


def test_the_guardrails_of_a_check_run_one_after_another_i_agent_15() -> None:
    run = thinking(guardrails=mixed())
    assert run.start()[-1] == guardrail("screen")
    assert judged(run, 0, {"pass": True, "reason": "Fine."}) == [guardrail("vet", 1)]
    assert judged(run, 1, {"pass": True}) == [guardrail("grade", 2)]
    assert judged(run, 2, {"pass": True}) == [model(1)]
    assert respond(run, output=7) == [guardrail("grade", 0, 7, "output")]
    assert judged(run, 0, {"pass": True}, "output") == [guardrail("screen", 1, 7, "output")]
    assert judged(run, 1, {"pass": True}, "output")[0] == completed(7)


@pytest.mark.parametrize("check", ["input", "output"])
@pytest.mark.parametrize(
    ("reason", "message"),
    [
        (None, None),
        ("Names a person.", "Names a person."),
        ("", None),
        ("x" * 4096, "x" * 4096),
        ("x" * 4097, "x" * 4096),
    ],
)
def test_a_verdict_that_does_not_pass_fails_the_step_i_agent_15(
    check: str, reason: str | None, message: str | None
) -> None:
    run = thinking(guardrails=guards("screen", "grade", "vet", check=check))
    run.start()
    if check == "output":
        respond(run, output=7)
    judged(run, 0, {"pass": True}, check)
    given: JsonObject = {} if reason is None else {"reason": reason}
    error: JsonObject = {} if message is None else {"message": message}
    payload: JsonObject = {"guardrail": {"check": check, "index": 1}, **given}
    found = judged(run, 1, {"pass": False, **given}, check)
    assert found == failed("guardrail-failed", **error, payload=payload)


@pytest.mark.parametrize("check", ["input", "output"])
def test_a_guardrail_waits_for_the_approval_of_its_effects_i_agent_14(check: str) -> None:
    run = thinking(guardrails=guards("screen", "vet", "helper", check=check), approvals=SENDING)
    run.start()
    value: JsonValue = DATA
    if check == "output":
        value = 7
        respond(run, output=7)
    needed: list[tuple[str, list[JsonValue]]] = [("vet", ["message.send"]), ("helper", SENT)]
    for index, (name, effects) in enumerate(needed, 1):
        about: JsonObject = {"check": check, "index": index}
        wanted = approval(name, effects, guardrail=about, arguments=value)
        assert judged(run, index - 1, {"pass": True}, check) == [wanted]
        # A verdict counts only for a guardrail that was called.
        assert judged(run, index, {"pass": True}, check) == []
        assert decided(run, "granted", guardrail=about) == [guardrail(name, index, value, check)]
        assert decided(run, "granted", guardrail=about) == []


@pytest.mark.parametrize("reason", [{}, {"reason": "Not today."}])
def test_a_guardrail_that_is_refused_fails_the_step_i_agent_8(reason: JsonObject) -> None:
    run = thinking(guardrails=guards("vet"), approvals=SENDING)
    assert run.start()[-1]["type"] == "request-approval"
    message: JsonObject = {"message": reason["reason"]} if reason else {}
    found = decided(run, "denied", guardrail={"check": "input", "index": 0}, **reason)
    assert found == failed("approval-denied", **message)


# --- timeout, cancellation and resumption --------------------------------------------------------


def test_the_timeout_cancels_the_timer_of_a_retry_i_agent_10() -> None:
    run = thinking({"timeout": "1m", "retry": {"maxAttempts": 2}})
    run.start()
    broke(run)
    assert run.send("timer.fired", timer=f"{A}/timeout") == [
        command("cancel-timer", timer=f"{A}/model-1/retry-2"),
        *failed("timeout"),
    ]
    assert run.send("timer.fired", timer=f"{A}/model-1/retry-2") == []


def test_what_is_outstanding_at_the_timeout_is_abandoned_i_agent_10() -> None:
    run = thinking({"timeout": "1m"}, approvals=SENDING)
    run.start()
    ask(run, "look", "send")
    assert run.send("timer.fired", timer=f"{A}/timeout") == failed("timeout")
    assert returned(run, 1, 0) == []
    assert decided(run, "granted", turn=1, index=1) == []


def test_a_cancelled_agent_makes_no_further_call_i_cancel_1() -> None:
    both: JsonObject = {
        "kind": "parallel",
        "branches": {
            "a": graph(
                {
                    "think": {
                        "kind": "agent",
                        "uses": "helper@^1",
                        "with": DATA,
                        "timeout": "1m",
                        "retry": {"maxAttempts": 2},
                        "next": "enda",
                    },
                    "enda": {"kind": "end", "output": 1},
                }
            ),
            "b": graph(
                {
                    "hold": {
                        "kind": "wait",
                        "until": {"type": "signal", "signal": "go"},
                        "next": "endb",
                    },
                    "endb": {"kind": "end", "fail": {"error": "lab/spilt"}},
                }
            ),
        },
        "next": "done",
    }
    run = Run(
        process({"both": both, "done": {"kind": "end", "output": 1}}),
        *SKILLS.values(),
        pins=PINS.values(),
        kinds=THINKING,
    )
    run.start()
    at = "both#1.a/think#1"
    about: JsonObject = {"activation": at, "turn": 1, "attempt": 1}
    run.send("agent.model-call-failed", **about, error={"type": "unavailable"})
    found = run.send("signal.received", name="go")
    assert found[3:6] == [
        command("cancel-timer", timer=f"{at}/timeout"),
        command("cancel-timer", timer=f"{at}/model-1/retry-2"),
        command("cancel-step", activation=at, reason="join"),
    ]


def test_a_step_that_is_entered_again_begins_anew() -> None:
    """Neither the turns nor the budget of the first visit count for the second."""
    run = thinking({"onError": "think"}, maxTurns=1, budget={"tokens": 15})
    run.start()
    found = ask(run, "look")
    key = "run-1/think#2/model-1"
    assert found[1:] == [
        {**scheduled(), "activation": "think#2"},
        command("call-model", activation="think#2", turn=1, attempt=1, idempotencyKey=key),
    ]
