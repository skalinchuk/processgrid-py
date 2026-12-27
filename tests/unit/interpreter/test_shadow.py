"""Shadow runs: what is kept, what is suppressed, and the commands in place of a suppressed call."""

import pytest
from tests.unit.interpreter.runs import Run, command, pin, process, skill, uses
from tests.unit.interpreter.steps.test_agent import (
    SENDING,
    SENT,
    TIMER,
    failed,
    guardrail,
    guards,
    judged,
    model,
    respond,
    scheduled,
    thinking,
    tool,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.events import (
    EventRunStarted,
    RunShadow,
    ShadowRunStarted,
    event_json,
    read_event,
    shadow_of,
)
from processgrid.core.interpreter.shadow import EFFECT_SUPPRESSED, is_kept

LIVE_RUN = "run-0"


def shadowed(run: Run) -> Run:
    """Return ``run`` as a shadow run: its ``run.started`` has ``shadow``."""
    run.history[0] = {**run.history[0], "shadow": {"runId": LIVE_RUN}}
    return run


def suppressed(*effects: str) -> JsonObject:
    """Return the error of a call that a shadow run suppresses, with ``effects``."""
    listed: list[JsonValue] = list(effects)
    return {"type": EFFECT_SUPPRESSED, "payload": {"effects": listed}}


@pytest.mark.parametrize(
    ("effect", "kept"),
    [
        ("network.read", True),
        ("database.read", True),
        ("lab-instruments/balance.read", True),
        ("model.invoke", True),
        ("database.write", False),
        ("message.send", False),
        ("model.train", False),
        ("read", True),
        ("network.reader", False),
        ("lab/read.write", False),
    ],
)
def test_the_effects_a_shadow_run_keeps(effect: str, kept: bool) -> None:
    assert is_kept(effect) is kept


def test_run_started_with_shadow_is_read_and_written_back() -> None:
    run = shadowed(Run(process({"done": {"kind": "end", "output": 1}})))
    started = read_event(run.history[0])
    assert isinstance(started, ShadowRunStarted)
    assert shadow_of(started) == RunShadow(runId=LIVE_RUN)
    assert event_json(started)["shadow"] == {"runId": LIVE_RUN}
    live = read_event(Run(process({"done": {"kind": "end", "output": 1}})).history[0])
    assert type(live) is EventRunStarted
    assert shadow_of(live) is None


def weighing(*effects: str, **members: JsonValue) -> Run:
    """Return a run of a ``skill`` step whose skill declares ``effects``."""
    step: JsonObject = {"kind": "skill", "uses": "weigh@^1", "with": {"n": 3}, **members}
    called = skill("weigh")
    spec = called["spec"]
    assert isinstance(spec, dict)
    declared: list[JsonValue] = list(effects)
    weigh: JsonObject = {**called, "spec": {**spec, "effects": declared}}
    steps: JsonObject = {
        "weigh": {**step, "next": "done"},
        "done": {"kind": "end", "output": 1},
        "caught": {"kind": "end", "output": "${ steps.weigh.error.type }"},
    }
    return Run(process(steps), weigh, pins=[pin("weigh")])


def entry(**members: JsonValue) -> JsonObject:
    found: JsonObject = {"kind": "skill", "uses": uses(pin("weigh")), "input": {"n": 3}}
    return command("schedule-step", activation="weigh#1", attempt=1, **found, **members)


def test_a_skill_that_writes_is_not_invoked_and_fails_without_a_retry() -> None:
    run = shadowed(
        weighing(
            "network.read",
            "database.write",
            "message.send",
            timeout="1m",
            retry={"maxAttempts": 3},
            onError="caught",
        )
    )
    assert run.start() == [
        entry(),
        command(
            "fail-step",
            activation="weigh#1",
            attempt=1,
            error=suppressed("database.write", "message.send"),
        ),
        command("schedule-step", activation="caught#1", attempt=1, kind="end"),
        command("complete-step", activation="caught#1", attempt=1, output=EFFECT_SUPPRESSED),
        command("complete-run", output=EFFECT_SUPPRESSED),
    ]


@pytest.mark.parametrize(
    "effects", [(), ("network.read", "model.invoke", "lab/balance.read"), ("database.read",)]
)
def test_a_skill_that_only_reads_is_invoked_as_in_a_live_run(effects: tuple[str, ...]) -> None:
    run = shadowed(weighing(*effects, timeout="1m"))
    invoked = entry(invocation={"idempotencyKey": "run-1/weigh#1"})
    assert run.start() == [
        invoked,
        command("start-timer", timer="weigh#1/timeout", duration=60_000),
    ]


def test_a_live_run_suppresses_nothing() -> None:
    run = weighing("database.write")
    assert run.start()[0] == entry(invocation={"idempotencyKey": "run-1/weigh#1"})


def test_a_human_step_asks_no_one() -> None:
    review: JsonObject = {
        "kind": "human",
        "title": "Review",
        "assignees": ["user:avery"],
        "timeout": "1h",
        "next": "done",
        "onError": "caught",
    }
    steps: JsonObject = {
        "review": review,
        "done": {"kind": "end", "output": 1},
        "caught": {"kind": "end", "output": "${ steps.review.error.type }"},
    }
    found = shadowed(Run(process(steps))).start()
    assert found[:2] == [
        command("schedule-step", activation="review#1", attempt=1, kind="human"),
        command("fail-step", activation="review#1", attempt=1, error={"type": EFFECT_SUPPRESSED}),
    ]
    # An expression that cannot be evaluated fails the entry as in a live run.
    broken = {**review, "title": "${ string(1 / 0) }"}
    error = shadowed(Run(process({**steps, "review": broken}))).start()[1]
    assert error["error"] == {"type": "expression-error", "payload": {"code": "PGX301"}}


def calls(*names: str) -> list[JsonValue]:
    return [{"name": name, "arguments": {"q": "Which shelf?"}} for name in names]


def test_a_tool_call_that_sends_is_rejected_and_resolves_its_turn() -> None:
    run = shadowed(thinking())
    run.start()
    assert respond(run, toolCalls=calls("send")) == [
        command(
            "reject-tool-call",
            activation="think#1",
            turn=1,
            index=0,
            error=suppressed("message.send", "network.write"),
        ),
        model(2),
    ]


def test_a_tool_call_that_reads_is_made_and_one_that_needs_an_approval_is_rejected() -> None:
    run = shadowed(thinking(approvals=[{"effect": "database.read"}]))
    run.start()
    found = respond(run, toolCalls=calls("look", "send", "nothing"))
    assert found == [
        command(
            "reject-tool-call",
            activation="think#1",
            turn=1,
            index=0,
            error=suppressed("database.read"),
        ),
        command(
            "reject-tool-call",
            activation="think#1",
            turn=1,
            index=1,
            error=suppressed("message.send", "network.write"),
        ),
        command(
            "reject-tool-call",
            activation="think#1",
            turn=1,
            index=2,
            error={"type": "tool-not-allowed"},
        ),
        model(2),
    ]
    live = shadowed(thinking())
    live.start()
    assert respond(live, toolCalls=calls("look")) == [tool(1, 0)]


def test_a_live_run_asks_for_the_approval() -> None:
    run = thinking(approvals=SENDING)
    run.start()
    (asked,) = respond(run, toolCalls=calls("send"))
    assert asked["type"] == "request-approval"
    assert asked["effects"] == SENT


def test_a_first_input_guardrail_that_sends_fails_the_entry_without_a_timer() -> None:
    run = shadowed(thinking({"timeout": "1m"}, guardrails=guards("vet")))
    assert run.start() == [
        scheduled(),
        *failed(EFFECT_SUPPRESSED, payload={"effects": ["message.send"]}),
    ]
    approved = shadowed(
        thinking({"timeout": "1m"}, guardrails=guards("screen"), approvals=[{"effect": "x.read"}])
    )
    assert approved.start() == [scheduled(), TIMER, guardrail("screen")]


def test_a_first_input_guardrail_to_approve_fails_the_entry() -> None:
    policy: JsonObject = {"guardrails": guards("look"), "approvals": [{"effect": "database.read"}]}
    found = shadowed(thinking({"timeout": "1m"}, **policy)).start()
    assert found == [
        scheduled(),
        *failed(EFFECT_SUPPRESSED, payload={"effects": ["database.read"]}),
    ]


def test_a_later_guardrail_that_sends_fails_the_step() -> None:
    run = shadowed(thinking(guardrails=guards("screen", "vet")))
    assert run.start() == [scheduled(), guardrail("screen")]
    found = judged(run, 0, {"pass": True})
    assert found == failed(EFFECT_SUPPRESSED, payload={"effects": ["message.send"]})
    output = shadowed(thinking(guardrails=guards("vet", check="output")))
    assert output.start() == [scheduled(), model(1)]
    assert respond(output, output=3) == failed(
        EFFECT_SUPPRESSED, payload={"effects": ["message.send"]}
    )


def test_a_later_guardrail_to_approve_fails_the_step() -> None:
    policy: JsonObject = {
        "guardrails": guards("screen", "look"),
        "approvals": [{"effect": "database.read"}],
    }
    run = shadowed(thinking(**policy))
    assert run.start() == [scheduled(), guardrail("screen")]
    found = judged(run, 0, {"pass": True})
    assert found == failed(EFFECT_SUPPRESSED, payload={"effects": ["database.read"]})
