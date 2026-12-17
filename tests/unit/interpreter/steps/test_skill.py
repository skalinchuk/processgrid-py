"""The ``skill`` step."""

import pytest
from tests.unit.interpreter.runs import Run, command, pin, process, skill, uses

from processgrid.core._json import JsonObject, JsonValue

ERROR: JsonObject = {"type": "unavailable", "message": "No answer."}
TIMEOUT: JsonObject = {"type": "timeout"}
NUMBER: JsonObject = {
    "type": "object",
    "properties": {"n": {"type": "integer"}},
    "required": ["n"],
}
SCHEDULED = command(
    "schedule-step",
    activation="weigh#1",
    attempt=1,
    kind="skill",
    uses=uses(pin("weigh")),
    input={"n": 3},
    invocation={"idempotencyKey": "run-1/weigh#1"},
)
RETRY: JsonObject = {"maxAttempts": 2, "backoff": {"delay": "2s"}}


def weighing(
    given: JsonObject | None = None, *, accepts: JsonObject | None = None, **members: JsonValue
) -> Run:
    """Return a run of a ``skill`` step with the input ``given``, and of what follows it."""
    if given is not None:
        members["with"] = given
    step: JsonObject = {"kind": "skill", "uses": "weigh@^1", "next": "done", **members}
    steps: JsonObject = {
        "weigh": step,
        "done": {"kind": "end", "output": "${ steps.weigh.output }"},
        "caught": {"kind": "end", "output": "${ steps.weigh.error.type }"},
    }
    if "onError" not in members:
        del steps["caught"]
    called = skill("weigh", input_type=accepts or NUMBER, output_type={"type": "integer"})
    return Run(process(steps), called, pins=[pin("weigh")])


def test_the_entry_delivers_the_invocation_and_then_starts_the_timeout_i_skill_1() -> None:
    given: JsonObject = {"n": "${ 1 + 2 }"}
    assert weighing(given).start() == [SCHEDULED]
    assert weighing(given, timeout="1m").start() == [
        SCHEDULED,
        command("start-timer", timer="weigh#1/timeout", duration=60_000),
    ]


def test_a_step_without_an_input_sends_the_empty_object_i_skill_1() -> None:
    (scheduled,) = weighing(accepts={"type": "object"}).start()
    assert scheduled == {**SCHEDULED, "input": {}}


@pytest.mark.parametrize(
    ("given", "sent", "error"),
    [
        (
            {"n": "${ 1 / 0 }"},
            {},
            {"type": "expression-error", "payload": {"code": "PGX301"}},
        ),
        ({"n": "three"}, {"input": {"n": "three"}}, {"type": "input-invalid"}),
    ],
)
def test_an_input_that_cannot_be_sent_delivers_nothing_i_skill_1(
    given: JsonObject, sent: JsonObject, error: JsonObject
) -> None:
    run = weighing(given, timeout="1m", retry=RETRY)
    assert run.start() == [
        command(
            "schedule-step",
            activation="weigh#1",
            attempt=1,
            kind="skill",
            uses=uses(pin("weigh")),
            **sent,
        ),
        command("fail-step", activation="weigh#1", attempt=1, error=error),
        command("fail-run", error=error),
    ]


def test_the_start_of_an_execution_emits_nothing_i_skill_2() -> None:
    run = weighing({"n": 3})
    run.start()
    assert run.send("step.started", activation="weigh#1", attempt=1) == []


def test_a_result_completes_the_step_i_skill_3() -> None:
    run = weighing({"n": 3}, timeout="1m")
    run.start()
    assert run.send("step.completed", activation="weigh#1", attempt=1, output=7) == [
        command("cancel-timer", timer="weigh#1/timeout"),
        command("schedule-step", activation="done#1", attempt=1, kind="end"),
        command("complete-step", activation="done#1", attempt=1, output=7),
        command("complete-run", output=7),
    ]


def test_a_failure_is_retried_with_the_same_input_and_key_i_skill_3_i_skill_5() -> None:
    run = weighing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    assert run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR) == [
        command(
            "schedule-retry", activation="weigh#1", attempt=2, delay=2000, timer="weigh#1/retry-2"
        )
    ]
    assert run.send("timer.fired", timer="weigh#1/retry-2") == [{**SCHEDULED, "attempt": 2}]
    # A late result of the first attempt is stale.
    assert run.send("step.completed", activation="weigh#1", attempt=1, output=7) == []
    assert run.send("step.failed", activation="weigh#1", attempt=2, error=ERROR) == [
        command("cancel-timer", timer="weigh#1/timeout"),
        command("fail-run", error=ERROR),
    ]


def test_a_timeout_fails_the_step_and_a_later_result_is_stale_i_skill_4() -> None:
    run = weighing({"n": 3}, timeout="1m", retry=RETRY, onError="caught")
    run.start()
    assert run.send("timer.fired", timer="weigh#1/timeout") == [
        command("fail-step", activation="weigh#1", attempt=1, error=TIMEOUT),
        command("schedule-step", activation="caught#1", attempt=1, kind="end"),
        command("complete-step", activation="caught#1", attempt=1, output="timeout"),
        command("complete-run", output="timeout"),
    ]
    assert run.send("step.completed", activation="weigh#1", attempt=1, output=7) == []


def test_a_timeout_while_a_retry_waits_cancels_its_timer_i_skill_4() -> None:
    run = weighing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    assert run.send("timer.fired", timer="weigh#1/timeout") == [
        command("cancel-timer", timer="weigh#1/retry-2"),
        command("fail-step", activation="weigh#1", attempt=1, error=TIMEOUT),
        command("fail-run", error=TIMEOUT),
    ]


@pytest.mark.parametrize("waiting", [False, True])
def test_cancelling_the_run_cancels_the_step_and_its_timers_i_cancel_1(waiting: bool) -> None:
    run = weighing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    timers = ["weigh#1/timeout"]
    if waiting:
        run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
        timers.append("weigh#1/retry-2")
    assert run.send("run.cancel-requested") == [
        *(command("cancel-timer", timer=timer) for timer in timers),
        command("cancel-step", activation="weigh#1", reason="run-cancelled"),
        command("cancel-run"),
    ]
    assert run.send("step.completed", activation="weigh#1", attempt=1, output=7) == []
