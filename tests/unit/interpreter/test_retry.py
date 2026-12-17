"""The attempts of a step after the first, and their exact delays."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, pin, process, skill, uses

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.retry import delay
from processgrid.core.validator.graphs import Graph, Step

END: JsonObject = {"kind": "end", "output": {}}
ERROR: JsonObject = {"type": "unavailable"}


def step(backoff: JsonObject | None) -> Step:
    retry: JsonObject = {"maxAttempts": 9, **({} if backoff is None else {"backoff": backoff})}
    return Step("weigh", "/spec/steps/weigh", {"retry": retry}, Graph("/spec", "weigh", {}, None))


@pytest.mark.parametrize(
    ("backoff", "delays"),
    [
        (None, [0, 0, 0]),
        ({"delay": "2s"}, [2000, 2000, 2000]),
        ({"delay": "2s", "multiplier": 3}, [2000, 6000, 18000]),
        ({"delay": "2s", "multiplier": 3, "maxDelay": "6s"}, [2000, 6000, 6000]),
        ({"delay": "9s", "maxDelay": "6s"}, [6000, 6000, 6000]),
        # 15 * 1.1 = 16.5 and 15 * 1.21 = 18.15: rounded down, not to the nearest.
        ({"delay": "15ms", "multiplier": Decimal("1.1")}, [15, 16, 18]),
        # 1000 * 1.001^2 = 1002.001, and 100 * 1.1^2 is 121 exactly: no binary fraction is used.
        ({"delay": "1s", "multiplier": Decimal("1.001")}, [1000, 1001, 1002]),
        ({"delay": "100ms", "multiplier": Decimal("1.1")}, [100, 110, 121]),
        ({"delay": "1s", "multiplier": Decimal("2.5"), "maxDelay": "2501ms"}, [1000, 2500, 2501]),
        # The smaller is taken before the rounding: 2.5 * 5 = 12.5 is under 13.
        ({"delay": "5ms", "multiplier": Decimal("2.5"), "maxDelay": "13ms"}, [5, 12, 13]),
    ],
)
def test_a_delay_is_computed_exactly_and_rounded_down_i_retry_3(
    backoff: JsonObject | None, delays: list[int]
) -> None:
    found = [delay(step(backoff), attempt) for attempt in (1, 2, 3)]
    assert found == delays
    assert all(type(each) is int for each in found)


def test_a_delay_stays_exact_beyond_the_digits_of_a_decimal_i_retry_3() -> None:
    backoff: JsonObject = {"delay": "1h", "multiplier": Decimal("1.000001")}
    assert delay(step(backoff), 100) == 3_600_000 * 1_000_001**99 // 1_000_000**99


def weighing(**policy: JsonValue) -> Run:
    weigh: JsonObject = {
        "kind": "skill",
        "uses": "weigh@^1",
        "with": {"n": "${ 1 + 1 }"},
        "next": "done",
        **policy,
    }
    return Run(
        process({"weigh": weigh, "done": END}), skill("weigh"), pins=[pin("weigh")], kinds=KINDS
    )


BACKOFF: JsonObject = {"maxAttempts": 3, "backoff": {"delay": "1s", "multiplier": 2}}


def test_a_failed_attempt_is_retried_after_its_delay_i_retry_3_i_retry_4() -> None:
    run = weighing(retry=BACKOFF, timeout="1m")
    first = run.start()[0]
    for attempt, after in ((2, 1000), (3, 2000)):
        timer = f"weigh#1/retry-{attempt}"
        # The timeout of the step keeps running.
        failed = run.send("step.failed", activation="weigh#1", attempt=attempt - 1, error=ERROR)
        assert failed == [
            command(
                "schedule-retry", activation="weigh#1", attempt=attempt, delay=after, timer=timer
            )
        ]
        assert run.send("timer.fired", timer=timer) == [{**first, "attempt": attempt}]
    assert first["input"] == {"n": 2}
    assert first["uses"] == uses(pin("weigh"))
    assert first["invocation"] == {"idempotencyKey": "run-1/weigh#1"}
    assert run.state().activations["weigh#1"].timers == ["weigh#1/timeout"]
    assert run.send("step.failed", activation="weigh#1", attempt=3, error=ERROR) == [
        command("cancel-timer", timer="weigh#1/timeout"),
        command("fail-run", error=ERROR),
    ]


def test_a_retry_without_a_backoff_follows_at_once_i_retry_3() -> None:
    run = weighing(retry={"maxAttempts": 2})
    run.start()
    (found,) = run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    assert (found["type"], found["delay"]) == ("schedule-retry", 0)


@pytest.mark.parametrize(
    ("policy", "kinds"),
    [
        ({}, ["fail-run"]),
        ({"retry": {"maxAttempts": 1}}, ["fail-run"]),
        ({"retry": {"maxAttempts": 2, "retryOn": ["timeout"]}}, ["fail-run"]),
        ({"retry": {"maxAttempts": 2, "retryOn": ["unavailable"]}}, ["schedule-retry"]),
    ],
)
def test_a_failure_is_retried_only_as_the_retry_says_i_retry_2(
    policy: JsonObject, kinds: list[str]
) -> None:
    run = weighing(**policy)
    run.start()
    found = run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    assert [each["type"] for each in found] == kinds


def test_an_attempt_without_an_invocation_is_delivered_by_its_kind_i_retry_4() -> None:
    child = process({"done": END})
    child["metadata"] = {"name": "pack", "version": "1.0.0"}
    pack: JsonObject = {
        "kind": "subprocess",
        "uses": "pack@^1",
        "with": {"n": 1},
        "retry": {"maxAttempts": 2},
        "next": "done",
    }
    run = Run(
        process({"pack": pack, "done": END}), child, pins=[pin("pack", kind="Process")], kinds=KINDS
    )
    first = run.start()
    assert [each["type"] for each in first] == ["schedule-step", "start-subprocess"]
    failed = run.send(
        "subprocess.failed", activation="pack#1", attempt=1, runId="run-1~1", error=ERROR
    )
    assert [each["type"] for each in failed] == ["fail-step", "schedule-retry"]
    assert run.send("timer.fired", timer="pack#1/retry-2") == [
        {**first[0], "attempt": 2},
        {**first[1], "attempt": 2, "runId": "run-1~2"},
    ]


def test_a_retry_keeps_an_input_that_is_null_and_one_that_is_absent_i_retry_4() -> None:
    inputs: list[JsonObject] = [{"input": None}, {}]
    for given in inputs:
        run = weighing(retry={"maxAttempts": 2})
        run.record(
            "step.scheduled",
            cause=1,
            activation="weigh#1",
            attempt=1,
            kind="skill",
            invocation={"idempotencyKey": "run-1/weigh#1"},
            **given,
        )
        run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
        (found,) = run.send("timer.fired", timer="weigh#1/retry-2")
        assert {name: found[name] for name in found if name == "input"} == given
        assert "uses" not in found
