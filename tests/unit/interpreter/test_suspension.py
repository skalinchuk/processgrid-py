"""Cancelling an activation with all it holds, and a run that resumes from its history."""

import pytest
from tests.unit.interpreter.runs import DIGEST, TIME, Run, graph, process, reaction

from processgrid.core._json import JsonObject
from processgrid.core.interpreter.commands import CancelReason, command_json
from processgrid.core.interpreter.suspension import cancel, cancel_within

END: JsonObject = {"kind": "end", "output": {}}
ASK: JsonObject = {
    "kind": "human",
    "title": "Look",
    "assignees": ["user:kim"],
    "form": {"type": "object"},
    "next": "seen",
}
PACK: JsonObject = {"kind": "subprocess", "uses": "pack@^1", "next": "packed"}
CHECKS: JsonObject = {
    "kind": "parallel",
    "branches": {
        "look": graph({"ask": ASK, "seen": END}),
        "pack": graph({"send": PACK, "packed": END}),
    },
    "next": "out",
}
STEPS: JsonObject = {
    "each": {
        "kind": "map",
        "items": "${ [1, 2] }",
        "body": graph({"checks": CHECKS, "out": END}),
        "next": "done",
    },
    "done": END,
}
PROCESS: JsonObject = {
    "kind": "Process",
    "package": "lab",
    "name": "pack",
    "version": "1.0.0",
    "digest": DIGEST,
}


def running() -> Run:
    """Return a run in two items, each in two branches that wait for a person and a child run."""
    run = Run(process(STEPS))

    def schedule(activation: str, kind: str) -> None:
        run.record("step.scheduled", cause=1, activation=activation, attempt=1, kind=kind)

    schedule("each#1", "map")
    run.record("timer.started", cause=1, timer="each#1/timeout", duration=5, fireAt=TIME)
    for index in (1, 0):
        schedule(f"each#1[{index}]/checks#1", "parallel")
    # The inner activations are scheduled in an order that is not that of their holders.
    for index in (0, 1):
        branch = f"each#1[{index}]/checks#1.look/ask#1"
        schedule(branch, "human")
        run.record(
            "human-task.created", cause=1, activation=branch, title="A", assignees=["user:kim"]
        )
        for purpose in ("due", "deadline-0"):
            run.record(
                "timer.started", cause=1, timer=f"{branch}/{purpose}", duration=5, fireAt=TIME
            )
    branch = "each#1[0]/checks#1.pack/send#1"
    schedule(branch, "subprocess")
    run.record(
        "subprocess.started",
        cause=1,
        activation=branch,
        attempt=1,
        process=PROCESS,
        mode="sync",
        runId="run-1~1",
    )
    return run


def cancelled(activation: str, reason: str) -> JsonObject:
    return {"type": "cancel-step", "activation": activation, "reason": reason}


def looking(index: int, reason: str) -> list[JsonObject]:
    """Return what cancels the branch ``look`` of the item ``index``."""
    ask = f"each#1[{index}]/checks#1.look/ask#1"
    return [
        {"type": "cancel-timer", "timer": f"{ask}/due"},
        {"type": "cancel-timer", "timer": f"{ask}/deadline-0"},
        {"type": "cancel-human-task", "activation": ask},
        cancelled(ask, reason),
    ]


def sending(reason: str) -> list[JsonObject]:
    """Return what cancels the branch ``pack`` of the first item."""
    send = "each#1[0]/checks#1.pack/send#1"
    stop: JsonObject = {"type": "cancel-subprocess", "activation": send, "attempt": 1}
    return [{**stop, "runId": "run-1~1"}, cancelled(send, reason)]


def items(reason: str) -> list[JsonObject]:
    return [
        *looking(1, reason),
        cancelled("each#1[1]/checks#1", reason),
        *looking(0, reason),
        *sending(reason),
        cancelled("each#1[0]/checks#1", reason),
    ]


@pytest.mark.parametrize("reason", ["run-cancelled", "join", "timeout"])
def test_an_activation_is_cancelled_with_all_it_holds_i_cancel_1(reason: CancelReason) -> None:
    it = reaction(running())
    cancel(it, it.state.activations["each#1"], reason)
    found = [{k: v for k, v in command_json(c).items() if k != "cause"} for c in it.commands]
    timer: JsonObject = {"type": "cancel-timer", "timer": "each#1/timeout"}
    assert found == [*items(reason), timer, cancelled("each#1", reason)]
    assert not any(a.active for a in it.state.activations.values())


def test_what_an_activation_holds_is_cancelled_without_it() -> None:
    it = reaction(running())
    cancel_within(it, it.state.activations["each#1"], "join")
    found = [{k: v for k, v in command_json(c).items() if k != "cause"} for c in it.commands]
    assert found == items("join")
    assert [a.id for a in it.state.activations.values() if a.active] == ["each#1"]


def test_what_is_held_is_cancelled_in_the_order_of_its_scheduling_i_cancel_1() -> None:
    """That is not the order of the scope instances when one of them has gone further."""
    body = graph({"first": {**ASK, "next": "second"}, "second": ASK, "seen": END})
    each: JsonObject = {"kind": "map", "items": "${ [1, 2] }", "body": body, "next": "done"}
    run = Run(process({"each": each, "done": END}))

    def schedule(activation: str, kind: str) -> None:
        run.record("step.scheduled", cause=1, activation=activation, attempt=1, kind=kind)

    schedule("each#1", "map")
    schedule("each#1[0]/first#1", "human")
    schedule("each#1[1]/first#1", "human")
    run.record("step.completed", cause=1, activation="each#1[0]/first#1", attempt=1, output={})
    schedule("each#1[0]/second#1", "human")
    it = reaction(run)
    cancel_within(it, it.state.activations["each#1"], "join")
    found = [{k: v for k, v in command_json(c).items() if k != "cause"} for c in it.commands]
    assert found == [
        cancelled("each#1[1]/first#1", "join"),
        cancelled("each#1[0]/second#1", "join"),
    ]


def test_the_run_holds_the_activations_of_the_root_scope_instance() -> None:
    whole, root = (reaction(running()) for _ in range(2))
    cancel(whole, whole.state.activations["each#1"], "run-cancelled")
    cancel_within(root, None, "run-cancelled")
    assert root.commands == whole.commands
    ended = len(root.commands)
    cancel_within(root, None, "run-cancelled")
    assert len(root.commands) == ended


def test_a_detached_child_run_is_not_cancelled_i_cancel_3() -> None:
    run = Run(process({"send": {**PACK, "mode": "detached", "next": "done"}, "done": END}))
    run.record("step.scheduled", cause=1, activation="send#1", attempt=1, kind="subprocess")
    run.record(
        "subprocess.started",
        cause=1,
        activation="send#1",
        attempt=1,
        process=PROCESS,
        mode="detached",
        runId="run-1~1",
    )
    it = reaction(run)
    cancel_within(it, None, "run-cancelled")
    assert [c.type for c in it.commands] == ["cancel-step"]
