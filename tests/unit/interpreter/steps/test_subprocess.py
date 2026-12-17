"""The ``subprocess`` step."""

import pytest
from tests.unit.interpreter.runs import Run, command, manifest, pin, process, skill, uses

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.events import RunPin, model_json

ERROR: JsonObject = {"type": "lab/spilt", "message": "Lost.", "payload": {"ml": 2}}
TIMEOUT: JsonObject = {"type": "timeout"}
TOO_LONG: JsonObject = {"type": "execution-failed"}
PACK = pin("pack", kind="Process")
NUMBER: JsonObject = {
    "type": "object",
    "properties": {"n": {"type": "integer"}},
    "required": ["n"],
}
TIMER = command("start-timer", timer="pack#1/timeout", duration=60_000)
STOP = command("cancel-timer", timer="pack#1/timeout")
RETRY: JsonObject = {"maxAttempts": 3}


def packing(
    given: JsonObject | None = None,
    *,
    run: str = "run-1",
    accepts: JsonObject | None = None,
    written: JsonObject | None = None,
    **members: JsonValue,
) -> Run:
    """Return the run ``run`` of a ``subprocess`` step with the input ``given``."""
    step: JsonObject = {"kind": "subprocess", "uses": "pack@^1", "next": "done", **members}
    step.update(written or {})
    if given is not None:
        step["with"] = given
    steps: JsonObject = {
        "pack": step,
        "done": {"kind": "end", "output": "${ steps.pack.output }"},
    }
    if "onError" in members:
        steps["caught"] = {"kind": "end", "output": "${ steps.pack.error.type }"}
    spec: JsonObject = {
        "input": accepts or NUMBER,
        "output": {"type": "integer"},
        "start": "end",
        "steps": {"end": {"kind": "end", "output": 1}},
    }
    found = Run(process(steps), manifest("Process", "pack", spec), pins=[PACK])
    found.history[0]["runId"] = run
    return found


def scheduled(attempt: int = 1, **members: JsonValue) -> JsonObject:
    given: JsonObject = {"uses": uses(PACK), "input": {"n": 3}, **members}
    return command(
        "schedule-step", activation="pack#1", attempt=attempt, kind="subprocess", **given
    )


def starting(run: str, attempt: int = 1, mode: str = "sync") -> JsonObject:
    return command(
        "start-subprocess",
        activation="pack#1",
        attempt=attempt,
        process=uses(PACK),
        mode=mode,
        runId=run,
        input={"n": 3},
    )


def failing(attempt: int, error: JsonObject) -> JsonObject:
    return command("fail-step", activation="pack#1", attempt=attempt, error=error)


def retrying(attempt: int) -> JsonObject:
    return command(
        "schedule-retry",
        activation="pack#1",
        attempt=attempt,
        delay=0,
        timer=f"pack#1/retry-{attempt}",
    )


def child_failed(run: Run, attempt: int = 1) -> list[JsonObject]:
    """Return the reaction to the failure of the child run of ``attempt``."""
    number = run.history[0]["runId"]
    return run.send(
        "subprocess.failed",
        activation="pack#1",
        attempt=attempt,
        runId=f"{number}~{attempt}",
        error=ERROR,
    )


def child_completed(run: Run, attempt: int = 1) -> list[JsonObject]:
    return run.send(
        "subprocess.completed",
        activation="pack#1",
        attempt=attempt,
        runId=f"run-1~{attempt}",
        output=7,
    )


# --- the entry -----------------------------------------------------------------------------------


@pytest.mark.parametrize("written", [{}, {"mode": "sync"}])
def test_a_synchronous_step_starts_its_child_and_waits_i_sub_1(written: JsonObject) -> None:
    given: JsonObject = {"n": "${ 1 + 2 }"}
    assert packing(given, written=written).start() == [scheduled(), starting("run-1~1")]
    timed = packing(given, timeout="1m", written=written).start()
    assert timed == [scheduled(), TIMER, starting("run-1~1")]


def test_a_step_without_an_input_sends_the_empty_object_i_sub_1() -> None:
    first, second = packing(accepts={"type": "object"}).start()
    assert (first["input"], second["input"]) == ({}, {})


def test_a_detached_step_completes_with_its_child_i_sub_1_i_sub_6() -> None:
    """Its timeout and its retry have nothing to act on."""
    run = packing({"n": 3}, mode="detached", timeout="1m", retry=RETRY)
    output: JsonObject = {"runId": "run-1~1"}
    assert run.start() == [
        scheduled(),
        starting("run-1~1", mode="detached"),
        command("complete-step", activation="pack#1", attempt=1, output=output),
        command("schedule-step", activation="done#1", attempt=1, kind="end"),
        command("complete-step", activation="done#1", attempt=1, output=output),
        command("complete-run", output=output),
    ]


@pytest.mark.parametrize("mode", ["sync", "detached"])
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
def test_an_input_that_cannot_be_sent_starts_no_child_i_sub_1(
    mode: str, given: JsonObject, sent: JsonObject, error: JsonObject
) -> None:
    run = packing(given, mode=mode, timeout="1m", retry=RETRY)
    entry = command(
        "schedule-step", activation="pack#1", attempt=1, kind="subprocess", uses=uses(PACK), **sent
    )
    assert run.start() == [entry, failing(1, error), command("fail-run", error=error)]


@pytest.mark.parametrize("mode", ["sync", "detached"])
def test_a_child_identifier_that_is_too_long_fails_the_entry_i_sub_1(mode: str) -> None:
    fits, over = "r" * 126, "r" * 127
    found = packing({"n": 3}, run=fits, mode=mode).start()
    assert found[1] == starting(f"{fits}~1", mode=mode)
    assert len(f"{fits}~1") == 128
    # The failure starts no timer and is not retried.
    run = packing({"n": 3}, run=over, mode=mode, timeout="1m", retry=RETRY)
    assert run.start() == [
        scheduled(),
        failing(1, TOO_LONG),
        command("fail-run", error=TOO_LONG),
    ]


def test_every_child_of_a_run_has_the_next_number_i_sub_1() -> None:
    """The children of detached steps count, and those of steps visited again."""
    call: JsonObject = {"kind": "subprocess", "uses": "pack@^1"}
    steps: JsonObject = {
        "first": {**call, "mode": "detached", "next": "second"},
        "second": {**call, "next": "first"},
    }
    spec: JsonObject = {
        "input": {"type": "object"},
        "output": {},
        "start": "end",
        "steps": {"end": {"kind": "end", "output": 1}},
    }
    run = Run(process(steps), manifest("Process", "pack", spec), pins=[PACK])
    found = run.start()
    found += run.send(
        "subprocess.completed", activation="second#1", attempt=1, runId="run-1~2", output=1
    )
    children = [(e["activation"], e["runId"]) for e in found if e["type"] == "start-subprocess"]
    assert children == [
        ("first#1", "run-1~1"),
        ("second#1", "run-1~2"),
        ("first#2", "run-1~3"),
        ("second#2", "run-1~4"),
    ]


def test_the_pinned_process_leads_to_the_pins_of_the_child_i_run_3() -> None:
    """The engine gives them to the child run: what its process reaches, and nothing else."""
    called: JsonObject = {"kind": "skill", "uses": "seal@^1", "next": "end"}
    spec: JsonObject = {
        "input": {"type": "object"},
        "output": {},
        "start": "seal",
        "steps": {"seal": called, "end": {"kind": "end", "output": 1}},
    }
    steps: JsonObject = {
        "pack": {"kind": "subprocess", "uses": "pack@^1", "next": "weigh"},
        "weigh": {"kind": "skill", "uses": "weigh@^1", "next": "done"},
        "done": {"kind": "end", "output": {}},
    }
    pins = [pin("weigh"), pin("seal"), PACK]
    child = manifest("Process", "pack", spec)
    run = Run(process(steps), child, skill("seal"), skill("weigh"), pins=pins)
    started = run.start()[-1]
    process_pin = RunPin.model_validate(started["process"])
    assert [model_json(each) for each in run.program.reached(process_pin)] == [pin("seal")]


# --- the end of the child ------------------------------------------------------------------------


def test_the_output_of_the_child_completes_the_step_i_sub_2() -> None:
    run = packing({"n": 3}, timeout="1m")
    run.start()
    assert child_completed(run) == [
        command("complete-step", activation="pack#1", attempt=1, output=7),
        STOP,
        command("schedule-step", activation="done#1", attempt=1, kind="end"),
        command("complete-step", activation="done#1", attempt=1, output=7),
        command("complete-run", output=7),
    ]
    assert child_completed(run) == []


def test_the_failure_of_the_child_fails_the_step_unchanged_i_sub_3() -> None:
    run = packing({"n": 3}, timeout="1m")
    run.start()
    assert child_failed(run) == [failing(1, ERROR), STOP, command("fail-run", error=ERROR)]


def test_a_failure_of_the_child_follows_on_error_i_sub_3() -> None:
    run = packing({"n": 3}, onError="caught")
    run.start()
    found = child_failed(run)
    assert found[0] == failing(1, ERROR)
    assert found[-1] == command("complete-run", output="lab/spilt")


def test_a_later_attempt_is_a_new_child_with_the_first_input_i_sub_4() -> None:
    run = packing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    assert child_failed(run) == [failing(1, ERROR), retrying(2)]
    assert run.send("timer.fired", timer="pack#1/retry-2") == [
        scheduled(2),
        starting("run-1~2", 2),
    ]
    # The child run of the first attempt has ended: what is said of it now is stale.
    assert child_completed(run, 1) == []
    found = child_completed(run, 2)
    assert found[0] == command("complete-step", activation="pack#1", attempt=2, output=7)
    assert found[-1] == command("complete-run", output=7)


def test_the_last_attempt_that_fails_fails_the_step_i_sub_4() -> None:
    run = packing({"n": 3}, retry={"maxAttempts": 2})
    run.start()
    child_failed(run)
    run.send("timer.fired", timer="pack#1/retry-2")
    assert child_failed(run, 2) == [failing(2, ERROR), command("fail-run", error=ERROR)]


def test_a_later_child_identifier_that_is_too_long_fails_the_attempt_i_sub_4() -> None:
    """Nine children of a run of 126 characters have an identifier that fits; the tenth has not."""
    parent = "r" * 126
    run = packing({"n": 3}, run=parent, timeout="1m", retry={"maxAttempts": 12})
    run.start()
    for attempt in range(2, 10):
        assert child_failed(run, attempt - 1)[-1] == retrying(attempt)
        found = run.send("timer.fired", timer=f"pack#1/retry-{attempt}")
        assert found == [scheduled(attempt), starting(f"{parent}~{attempt}", attempt)]
    child_failed(run, 9)
    assert run.send("timer.fired", timer="pack#1/retry-10") == [
        scheduled(10),
        failing(10, TOO_LONG),
        STOP,
        command("fail-run", error=TOO_LONG),
    ]


# --- timeout and cancellation --------------------------------------------------------------------


def stopping(attempt: int) -> JsonObject:
    return command(
        "cancel-subprocess", activation="pack#1", attempt=attempt, runId=f"run-1~{attempt}"
    )


def test_a_timeout_cancels_the_child_of_the_current_attempt_i_sub_5() -> None:
    run = packing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    child_failed(run)
    run.send("timer.fired", timer="pack#1/retry-2")
    assert run.send("timer.fired", timer="pack#1/timeout") == [
        stopping(2),
        failing(2, TIMEOUT),
        command("fail-run", error=TIMEOUT),
    ]
    assert child_completed(run, 2) == []


def test_a_timeout_while_a_retry_waits_cancels_its_timer_i_sub_5() -> None:
    run = packing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    child_failed(run)
    assert run.send("timer.fired", timer="pack#1/timeout") == [
        command("cancel-timer", timer="pack#1/retry-2"),
        failing(1, TIMEOUT),
        command("fail-run", error=TIMEOUT),
    ]


def test_cancelling_the_run_cancels_a_child_that_runs_i_cancel_1() -> None:
    ending = [
        command("cancel-step", activation="pack#1", reason="run-cancelled"),
        command("cancel-run"),
    ]
    run = packing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    assert run.send("run.cancel-requested") == [STOP, stopping(1), *ending]
    run = packing({"n": 3}, timeout="1m", retry=RETRY)
    run.start()
    child_failed(run)
    waiting = command("cancel-timer", timer="pack#1/retry-2")
    assert run.send("run.cancel-requested") == [STOP, waiting, *ending]


def test_cancelling_the_run_leaves_a_detached_child_i_cancel_3() -> None:
    steps: JsonObject = {
        "pack": {"kind": "subprocess", "uses": "pack@^1", "mode": "detached", "next": "weigh"},
        "weigh": {"kind": "skill", "uses": "weigh@^1", "next": "done"},
        "done": {"kind": "end", "output": {}},
    }
    spec: JsonObject = {
        "input": {"type": "object"},
        "output": {},
        "start": "end",
        "steps": {"end": {"kind": "end", "output": 1}},
    }
    child = manifest("Process", "pack", spec)
    run = Run(process(steps), child, skill("weigh"), pins=[PACK, pin("weigh")])
    run.start()
    assert run.send("run.cancel-requested") == [
        command("cancel-step", activation="weigh#1", reason="run-cancelled"),
        command("cancel-run"),
    ]
