"""One call: the queue of events, the causes and sequences of commands, and the two limits."""

from collections.abc import Iterator

import pytest
from tests.unit.interpreter.runs import DIGEST, Run, process, reaction

from processgrid.core._json import JsonObject
from processgrid.core.interpreter import Kinds
from processgrid.core.interpreter.commands import (
    Command,
    call_guardrail,
    call_model,
    cancel_step,
    cancel_timer,
    complete_run,
    complete_step,
    fail_run,
    schedule_step,
    start_timer,
)
from processgrid.core.interpreter.events import RunError, RunGuardrail, RunPin
from processgrid.core.interpreter.reaction import Reaction, Stopped

STEPS: JsonObject = {
    "weigh": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
    "done": {"kind": "end", "output": {}},
}
PIN = RunPin(kind="Skill", package="lab", name="weigh", version="1.0.0", digest=DIGEST)


def fresh() -> Reaction:
    run = Run(process(STEPS))
    run.record("step.started", activation="weigh#1", attempt=1)
    return reaction(run)


def test_the_queue_begins_with_the_trigger_and_takes_every_command_i_react_2() -> None:
    it = fresh()
    event = it.next_event()
    assert event is not None
    assert (event.type, event.sequence) == ("step.started", 2)
    it.emit(schedule_step("weigh#1", "wait"))
    it.emit(start_timer("weigh#1/wait", duration=5))
    event = it.next_event()
    assert event is not None
    assert (event.type, event.sequence) == ("step.scheduled", 3)
    it.emit(cancel_timer("weigh#1/wait"))
    assert [(c.type, c.cause) for c in it.commands] == [
        ("schedule-step", 2),
        ("start-timer", 2),
        ("cancel-timer", 3),
    ]
    rest = [it.next_event() for _ in range(3)]
    assert [each and each.sequence for each in rest] == [4, 5, None]


def test_the_state_holds_what_was_emitted_i_react_3() -> None:
    it = fresh()
    it.emit(schedule_step("weigh#1", "wait"))
    weigh = it.state.activations["weigh#1"]
    assert weigh.active
    it.emit(start_timer("weigh#1/wait", duration=5))
    assert weigh.timers == ["weigh#1/wait"]
    it.emit(complete_step("weigh#1", output={}))
    assert not weigh.active


def test_nothing_is_reacted_to_once_the_run_ended_i_react_4() -> None:
    it = fresh()
    assert it.next_event() is not None
    it.emit(schedule_step("weigh#1", "wait"))
    it.emit(complete_run({}))
    assert it.next_event() is None


def test_the_timers_of_an_activation_are_cancelled_in_the_order_of_their_start() -> None:
    it = fresh()
    it.emit(schedule_step("weigh#1", "wait"))
    for purpose in ("wait", "timeout", "due"):
        it.emit(start_timer(f"weigh#1/{purpose}", duration=5))
    it.emit(cancel_timer("weigh#1/timeout"))
    before = len(it.commands)
    it.cancel_timers(it.state.activations["weigh#1"])
    cancelled = [getattr(c, "timer", None) for c in it.commands[before:]]
    assert cancelled == ["weigh#1/wait", "weigh#1/due"]


# --- the limits ----------------------------------------------------------------------------------


def stopped(act: Iterator[None]) -> str | None:
    """Return the limit that stops ``act``, ``None`` when nothing does."""
    try:
        list(act)
    except Stopped as found:
        return found.limit
    return None


def test_a_step_is_entered_a_thousand_times_in_a_scope_instance_i_react_5() -> None:
    it = fresh()

    def entries(scope: str, step: str, count: int) -> Iterator[None]:
        for _ in range(count):
            it.count_entry(scope, step)
            yield

    assert stopped(entries("", "weigh", 1000)) is None
    # Another step, and the same step in another scope instance, are counted apart.
    assert stopped(entries("", "done", 1000)) is None
    assert stopped(entries("each#1[0]", "weigh", 1000)) is None
    assert stopped(entries("", "weigh", 1)) == "loop-limit-exceeded"
    assert stopped(entries("each#1[0]", "weigh", 1)) == "loop-limit-exceeded"


def activation(length: int) -> str:
    return "a" * (length - 2) + "#1"


GUARD = RunGuardrail(check="input", index=0)


@pytest.mark.parametrize(
    ("at_the_bound", "over"),
    [
        (fail_run(RunError(type="timeout")), schedule_step(activation(1025), "wait")),
        (schedule_step("weigh#1", "wait"), cancel_step(activation(1025), "join")),
        (
            schedule_step("weigh#1", "wait", key="k" * 1300),
            schedule_step("weigh#1", "wait", key="k" * 1301),
        ),
        (
            start_timer("weigh#1/" + "t" * 1092, duration=5),
            start_timer("weigh#1/" + "t" * 1093, duration=5),
        ),
        (
            call_model("weigh#1", turn=1, attempt=1, key="k" * 1300),
            call_model("weigh#1", turn=1, attempt=1, key="k" * 1301),
        ),
        (
            call_guardrail("weigh#1", guardrail=GUARD, skill=PIN, value={}, key="k" * 1300),
            call_guardrail("weigh#1", guardrail=GUARD, skill=PIN, value={}, key="k" * 1301),
        ),
    ],
)
def test_an_identifier_over_its_bound_is_not_emitted_i_react_6(
    at_the_bound: Command, over: Command
) -> None:
    it = fresh()
    it.emit(schedule_step("weigh#1", "wait"))
    it.emit(at_the_bound)
    assert len(it.commands) == 2
    with pytest.raises(Stopped, match=r"^limit-exceeded$"):
        it.emit(over)
    assert len(it.commands) == 2


def test_an_activation_at_its_bound_is_emitted_i_react_6() -> None:
    name = "a" * 1022
    steps: JsonObject = {name: STEPS["weigh"], "done": STEPS["done"]}
    it = reaction(Run(process(steps)))
    it.emit(schedule_step(f"{name}#1", "wait"))
    assert it.state.activations[f"{name}#1"].active


def test_the_step_kinds_of_the_call_are_the_ones_given() -> None:
    kinds = Kinds([])
    assert reaction(Run(process(STEPS)), kinds=kinds).kinds is kinds
