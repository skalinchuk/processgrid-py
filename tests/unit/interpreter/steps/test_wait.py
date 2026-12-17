"""The rules of the ``wait`` step."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, graph, process

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Kinds
from processgrid.core.interpreter.steps.wait import Wait

WAITING: Kinds = KINDS.replacing(Wait())
END: JsonObject = {"kind": "end", "output": 1}
GRAMS: JsonObject = {
    "type": "object",
    "properties": {"grams": {"type": "number"}},
    "required": ["grams"],
}
STATE: JsonObject = {
    "state": {
        "type": "object",
        "properties": {"n": {"type": "integer"}},
        "required": ["n"],
    },
    "initialState": {"n": 0},
}
DATED: JsonObject = {
    "type": "object",
    "properties": {
        "at": {"type": "string", "format": "date-time"},
        "text": {"type": "string"},
    },
    "required": ["at", "text"],
}


def wait(until: JsonObject, following: str = "done", /, **members: JsonValue) -> JsonObject:
    return {"kind": "wait", "until": until, "next": following, **members}


def signal(name: str = "go", **payload: JsonValue) -> JsonObject:
    return {"type": "signal", "signal": name, **payload}


def when(condition: str) -> JsonObject:
    return {"type": "condition", "condition": f"${{ {condition} }}"}


def lasting(duration: str) -> JsonObject:
    return {"type": "duration", "duration": duration}


def alone(
    until: JsonObject,
    members: JsonObject | None = None,
    data: JsonValue = None,
    **policy: JsonValue,
) -> Run:
    """Return a run that waits first; a failure leads to a wait for the signal ``never``."""
    steps: JsonObject = {
        "hold": {**wait(until, onError="rest"), **policy},
        "rest": wait(signal("never")),
        "done": END,
    }
    typed: JsonObject = DATED if data is not None else {"type": "object"}
    return Run(process(steps, members, input_type=typed), data=data, kinds=WAITING)


def branches(members: JsonObject | None = None, /, **steps: JsonObject) -> Run:
    """Return a run of a parallel step; the steps of a branch begin with the first."""
    written: JsonObject = {name: graph({**each, f"end{name}": END}) for name, each in steps.items()}
    both: JsonObject = {"kind": "parallel", "branches": written, "next": "done"}
    return Run(process({"both": both, "done": END}, members), kinds=WAITING)


def scheduled(activation: str = "hold#1") -> JsonObject:
    return command("schedule-step", activation=activation, attempt=1, kind="wait")


def completed(
    activation: str = "hold#1", output: JsonValue = None, **members: JsonValue
) -> JsonObject:
    given: JsonValue = {} if output is None else output
    return command("complete-step", activation=activation, attempt=1, output=given, **members)


def failed(activation: str, error: JsonObject) -> JsonObject:
    return command("fail-step", activation=activation, attempt=1, error=error)


def broken(code: str) -> JsonObject:
    return {"type": "expression-error", "payload": {"code": code}}


TIMEOUT = command("start-timer", timer="hold#1/timeout", duration=60_000)


def completions(commands: list[JsonObject]) -> list[tuple[JsonValue, JsonValue]]:
    """Return the waits that the commands complete, each with the signal it consumes."""
    return [
        (each["activation"], each.get("signal"))
        for each in commands
        if each["type"] == "complete-step" and "hold" in str(each["activation"])
    ]


# --- a length of time and an instant -------------------------------------------------------------


def test_a_length_of_time_starts_its_timer_after_the_timeout_i_wait_1() -> None:
    timer = command("start-timer", timer="hold#1/wait", duration=90_000)
    assert alone(lasting("1m30s")).start() == [scheduled(), timer]
    assert alone(lasting("1m30s"), timeout="1m").start() == [scheduled(), TIMEOUT, timer]


@pytest.mark.parametrize(
    ("written", "at"),
    [
        ("2026-03-02T08:00:00.50+01:00", "2026-03-02T07:00:00.5Z"),
        ("${ input.at }", "2026-03-02T07:00:00.1234567Z"),
        ("${ timestamp(input.at) + duration('1h') }", "2026-03-02T08:00:00.1234567Z"),
    ],
)
def test_an_instant_starts_its_timer_in_utc_i_wait_2(written: str, at: str) -> None:
    data: JsonObject = {"at": "2026-03-02T08:00:00.12345670+01:00", "text": ""}
    run = alone({"type": "timestamp", "timestamp": written}, data=data, timeout="1m")
    timer = command("start-timer", timer="hold#1/wait", at=at)
    assert run.start() == [scheduled(), TIMEOUT, timer]


@pytest.mark.parametrize(
    ("written", "code"),
    [
        ("${ timestamp(input.text) }", "PGX308"),
        ("${ timestamp(string([1][input.text == 'soon' ? 4 : 0])) }", "PGX303"),
        # The instant is before the year 0000 in UTC.
        ("0000-01-01T00:00:00+01:00", "PGX308"),
    ],
)
def test_an_instant_that_cannot_be_evaluated_fails_the_entry_i_wait_2(
    written: str, code: str
) -> None:
    data: JsonObject = {"at": "2026-03-02T08:00:00Z", "text": "soon"}
    run = alone({"type": "timestamp", "timestamp": written}, data=data, timeout="1m")
    assert run.start() == [scheduled(), failed("hold#1", broken(code)), scheduled("rest#1")]


def test_the_timer_of_the_wait_completes_the_step_i_wait_3() -> None:
    run = alone(lasting("5s"), timeout="1m")
    run.start()
    found = run.send("timer.fired", timer="hold#1/wait")
    assert found[:2] == [completed(), command("cancel-timer", timer="hold#1/timeout")]
    assert found[-1] == command("complete-run", output=1)


# --- a signal ------------------------------------------------------------------------------------


def test_a_signal_that_is_not_there_is_waited_for_i_wait_4() -> None:
    assert alone(signal()).start() == [scheduled()]
    assert alone(signal(), timeout="1m").start() == [scheduled(), TIMEOUT]


def buffered(until: JsonObject, *signals: JsonObject) -> list[JsonObject]:
    """Return the entry of a wait for which ``signals`` came early, from the sequence 4 on."""
    steps: JsonObject = {
        "first": wait(signal("begin"), "hold"),
        "hold": wait(until, timeout="1m"),
        "done": END,
    }
    run = Run(process(steps), kinds=WAITING)
    run.start()
    for each in signals:
        assert run.send("signal.received", **each) == []
    found = run.send("signal.received", name="begin")
    return found[1:]


@pytest.mark.parametrize("payload", [None, 0, False, "", [], {"grams": Decimal("0.10")}])
def test_a_signal_that_came_early_completes_the_entry_i_wait_4(payload: JsonValue) -> None:
    found = buffered(signal(), {"name": "go", "payload": payload})
    expected = command("complete-step", activation="hold#1", attempt=1, output=payload, signal=3)
    assert found[:2] == [scheduled(), expected]
    assert not any(each["type"] == "start-timer" for each in found)


def test_a_signal_without_a_payload_gives_the_empty_object_i_wait_4() -> None:
    assert buffered(signal(), {"name": "go"})[1] == completed(output={}, signal=3)


def test_the_oldest_available_signal_is_taken_i_wait_5() -> None:
    other: JsonObject = {"name": "stop", "payload": {"grams": 1}}
    untyped: JsonObject = {"name": "go", "payload": {"grams": "much"}}
    bare: JsonObject = {"name": "go"}
    two: JsonObject = {"name": "go", "payload": {"grams": 2}}
    three: JsonObject = {"name": "go", "payload": {"grams": 3}}
    typed = signal(payload=GRAMS)
    found = buffered(typed, other, untyped, bare, two, three)
    assert found[1] == completed(output={"grams": 2}, signal=6)
    # None is available: the step waits.
    assert buffered(typed, other, untyped, bare) == [scheduled(), TIMEOUT]
    assert buffered(signal(), other, untyped, two)[1]["signal"] == 4


def test_a_missing_payload_is_checked_as_the_empty_object_i_wait_5() -> None:
    open_type: JsonObject = {"type": "object"}
    assert buffered(signal(payload=open_type), {"name": "go"})[1] == completed(output={}, signal=3)
    null: JsonObject = {"name": "go", "payload": None}
    assert buffered(signal(payload=open_type), null) == [scheduled(), TIMEOUT]


def test_a_signal_is_consumed_once_i_wait_5() -> None:
    steps: JsonObject = {
        "holdA": wait(signal(), "holdB"),
        "holdB": wait(signal(), "holdC"),
        "holdC": wait(signal()),
        "done": END,
    }
    run = Run(process(steps), kinds=WAITING)
    run.start()
    assert run.send("signal.received", name="go") == [
        completed("holdA#1", signal=3),
        scheduled("holdB#1"),
    ]
    run = Run(process({"first": wait(signal("begin"), "holdA"), **steps}), kinds=WAITING)
    run.start()
    run.send("signal.received", name="go")
    run.send("signal.received", name="go")
    found = run.send("signal.received", name="begin")
    assert completions(found) == [("holdA#1", 3), ("holdB#1", 4)]
    assert found[-1] == scheduled("holdC#1")


def test_a_signal_completes_the_wait_that_was_scheduled_first_i_wait_6() -> None:
    run = branches(
        None,
        a={"first": wait(signal("begin"), "holdA"), "holdA": wait(signal(), "enda")},
        b={"holdB": wait(signal(), "endb")},
        c={"holdC": wait(signal(payload=GRAMS), "endc")},
        d={"holdD": wait(lasting("1h"), "endd")},
    )
    run.start()
    run.send("signal.received", name="begin")
    sent = len(run.history) + 1
    assert completions(run.send("signal.received", name="go")) == [("both#1.b/holdB#1", sent)]
    sent = len(run.history) + 1
    heavy: JsonObject = {"grams": 1}
    found = run.send("signal.received", name="go", payload=heavy)
    assert completions(found) == [("both#1.c/holdC#1", sent)]
    assert found[0] == completed("both#1.c/holdC#1", heavy, signal=sent)
    sent = len(run.history) + 1
    assert completions(run.send("signal.received", name="go")) == [("both#1.a/holdA#1", sent)]


def test_a_signal_that_no_wait_takes_stays_available_i_wait_6() -> None:
    run = branches(
        None,
        a={"holdA": wait(signal(payload=GRAMS), "enda")},
        b={"first": wait(signal("begin"), "holdB"), "holdB": wait(signal(), "endb")},
    )
    run.start()
    sent = len(run.history) + 1
    assert run.send("signal.received", name="go", payload="light") == []
    assert completions(run.send("signal.received", name="begin")) == [("both#1.b/holdB#1", sent)]


# --- a condition ---------------------------------------------------------------------------------


def test_a_condition_is_evaluated_at_the_entry_i_wait_7() -> None:
    held = alone(when("state.n == 0"), STATE, timeout="1m").start()
    assert held[:2] == [scheduled(), completed()]
    assert not any(each["type"] == "start-timer" for each in held)
    assert alone(when("state.n == 1"), STATE, timeout="1m").start() == [scheduled(), TIMEOUT]
    assert alone(when("state.n == 1"), STATE).start() == [scheduled()]
    found = alone(when("1 / state.n == 1"), STATE, timeout="1m").start()
    assert found == [scheduled(), failed("hold#1", broken("PGX301")), scheduled("rest#1")]


def test_a_new_state_is_shown_to_every_condition_in_order_i_wait_8() -> None:
    note: JsonObject = {"kind": "set", "assign": {"n": 2}, "next": "endd"}
    run = branches(
        STATE,
        # Scheduled last, although its branch is the first.
        a={"first": wait(signal("begin"), "holdA"), "holdA": wait(when("state.n > 1"), "enda")},
        b={"holdB": wait(when("state.n > 1"), "endb")},
        c={"holdC": wait(when("state.n > 2"), "endc")},
        d={"start": wait(signal("change"), "note"), "note": note},
        e={"holdE": wait(signal(), "ende")},
    )
    run.start()
    run.send("signal.received", name="begin")
    found = run.send("signal.received", name="change")
    assert found[3]["type"] == "schedule-step"
    assert found[3]["activation"] == "both#1.d/endd#1"
    assert found[5:7] == [completed("both#1.b/holdB#1"), completed("both#1.a/holdA#1")]
    assert completions(found) == [("both#1.b/holdB#1", None), ("both#1.a/holdA#1", None)]


def test_a_condition_that_fails_later_fails_its_step_i_wait_8() -> None:
    note: JsonObject = {"kind": "set", "assign": {"n": 2}, "next": "endb"}
    run = branches(
        STATE,
        a={"holdA": wait(when("1 / (state.n - 2) == 5"), "enda", timeout="1m", onError="enda")},
        b={"start": wait(signal("change"), "note"), "note": note},
        c={"holdC": wait(when("state.n == 2"), "endc")},
    )
    run.start()
    found = run.send("signal.received", name="change")
    at = found.index(failed("both#1.a/holdA#1", broken("PGX301")))
    # A condition that fails does not keep the next one from being evaluated.
    assert found[at + 1] == completed("both#1.c/holdC#1")
    assert command("cancel-timer", timer="both#1.a/holdA#1/timeout") in found[at:]


# --- timeout and cancellation --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("until", "timers"),
    [
        (lasting("5s"), [command("cancel-timer", timer="hold#1/wait")]),
        (signal(), []),
        (when("state.n == 1"), []),
    ],
)
def test_the_timeout_cancels_the_timer_of_the_wait_i_wait_9(
    until: JsonObject, timers: list[JsonObject]
) -> None:
    run = alone(until, STATE, timeout="1m")
    run.start()
    assert run.send("timer.fired", timer="hold#1/timeout") == [
        *timers,
        failed("hold#1", {"type": "timeout"}),
        scheduled("rest#1"),
    ]
    # The signal comes too late for the step, and the timer is stale.
    assert run.send("signal.received", name="go") == []
    assert run.send("timer.fired", timer="hold#1/wait") == []


def test_a_cancelled_wait_cancels_its_timers_i_wait_10() -> None:
    run = alone(lasting("5s"), timeout="1m")
    run.start()
    assert run.send("run.cancel-requested") == [
        command("cancel-timer", timer="hold#1/timeout"),
        command("cancel-timer", timer="hold#1/wait"),
        command("cancel-step", activation="hold#1", reason="run-cancelled"),
        command("cancel-run"),
    ]
