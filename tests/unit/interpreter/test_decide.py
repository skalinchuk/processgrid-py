"""The contract of ``decide``: what it returns, what it refuses, and that it is deterministic."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.unit.interpreter.runs import Run, command, pin, process, scripted, uses

from processgrid.core._json import JsonObject
from processgrid.core.interpreter import Kinds, Unbuilt, command_json, decide, read_history
from processgrid.core.interpreter.commands import (
    complete_run,
    reject_tool_call,
    schedule_step,
    start_timer,
)
from processgrid.core.interpreter.entry import enter
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import Event
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.state import Activation

END: JsonObject = {"kind": "end", "output": {}}
HOLD: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "done"}


def scheduling(reaction: Reaction, entry: Entry) -> None:
    reaction.emit(schedule_step(entry.activation, entry.step.kind))


def holding(*kinds: str) -> Run:
    registered = Kinds([scripted(kind, scheduling) for kind in kinds])
    return Run(process({"hold": HOLD, "done": END}), kinds=registered)


def test_an_empty_history_is_answered_by_nothing_i_react_1() -> None:
    run = holding()
    assert decide(run.manifests, (), run.kinds) == ()


def test_an_event_that_a_command_recorded_is_answered_by_nothing_i_react_1() -> None:
    run = holding("wait")
    assert len(run.start()) == 1
    assert run.decide() == ()
    # Not even when the event would trigger a rule.
    run.record("step.completed", cause=1, activation="hold#1", attempt=1, output={})
    assert run.decide() == ()


def test_every_command_names_the_event_it_reacts_to_i_react_2() -> None:
    found = holding("wait").decide()
    assert not isinstance(found, Unbuilt)
    assert [command_json(each) for each in found] == [
        {**command("schedule-step", activation="hold#1", attempt=1, kind="wait"), "cause": 1}
    ]


def test_a_stale_event_is_answered_by_nothing_i_react_4() -> None:
    run = holding("wait")
    run.start()
    assert run.send("step.completed", activation="hold#1", attempt=2, output={}) == []
    assert run.send("timer.fired", timer="hold#1/wait") == []


@pytest.mark.parametrize(
    ("kind", "members"),
    [
        ("step.started", {"activation": "hold#1", "attempt": 1}),
        ("human-task.claimed", {"activation": "hold#1", "by": "user:kim"}),
    ],
)
def test_an_event_that_triggers_no_rule_is_answered_by_nothing(
    kind: str, members: JsonObject
) -> None:
    run = holding("wait")
    run.start()
    assert run.send(kind, **members) == []


def test_a_kind_without_a_module_gives_no_decision() -> None:
    assert holding("set").decide() == Unbuilt("the step kind 'wait'")


def test_the_kinds_are_those_of_the_engine_unless_others_are_given() -> None:
    steps: JsonObject = {
        "ask": {"kind": "nothing", "next": "done"},
        "done": END,
    }
    run = Run(process(steps))
    assert run.decide() == Unbuilt("the step kind 'nothing'")


def test_a_history_without_its_beginning_is_refused_i_decide_6() -> None:
    run = holding("wait")
    run.start()
    run.record("step.completed", activation="hold#1", attempt=1)
    with pytest.raises(ValueError, match=r"^a history begins with run\.started, not with step\."):
        decide(run.manifests, read_history(run.history[1:]), run.kinds)


def test_a_call_that_enters_a_step_too_often_is_stopped_i_react_5() -> None:
    def looping(reaction: Reaction, entry: Entry) -> None:
        scheduling(reaction, entry)
        for _ in range(1002):
            enter(reaction, "note", entry.scope)

    note: JsonObject = {"kind": "set", "assign": {}, "next": "done"}
    kinds = Kinds([scripted("wait", looping), scripted("set", scheduling)])
    run = Run(process({"hold": HOLD, "note": note, "done": END}), kinds=kinds)
    entered = ["hold#1", *(f"note#{n}" for n in range(1, 1001))]
    commands = run.start()
    scheduled = [each["activation"] for each in commands if each["type"] == "schedule-step"]
    assert scheduled == entered
    cancelled = [command("cancel-step", activation=a, reason="run-cancelled") for a in entered]
    error: JsonObject = {"type": "loop-limit-exceeded"}
    assert commands[1001:] == [*cancelled, command("fail-run", error=error)]


def test_an_identifier_over_its_bound_stops_the_call_i_react_6() -> None:
    def waiting(reaction: Reaction, entry: Entry) -> None:
        scheduling(reaction, entry)
        reaction.emit(start_timer(f"{entry.activation}/{'t' * 1100}", duration=5))
        reaction.emit(complete_run({}))

    run = Run(process({"hold": HOLD, "done": END}), kinds=Kinds([scripted("wait", waiting)]))
    assert run.start() == [
        command("schedule-step", activation="hold#1", attempt=1, kind="wait"),
        command("cancel-step", activation="hold#1", reason="run-cancelled"),
        command("fail-run", error={"type": "limit-exceeded"}),
    ]


def test_equal_inputs_have_equal_answers_i_decide_2() -> None:
    first, second = holding("wait"), holding("wait")
    assert first.decide() == second.decide()
    assert first.decide() == first.decide()


PROGRAM = """
import json
from tests.unit.interpreter.determinism import answers
print(json.dumps(answers(), default=str))
"""


def test_the_answers_do_not_depend_on_the_order_of_a_set_i_decide_2() -> None:
    root = Path(__file__).resolve().parents[3]
    found = {
        subprocess.run(  # noqa: S603 - this interpreter, on the program above
            [sys.executable, "-c", PROGRAM],
            cwd=root,
            env={
                **os.environ,
                "PYTHONHASHSEED": seed,
                "PYTHONPATH": os.pathsep.join(["", str(root), *sys.path]),
            },
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("0", "1", "2")
    }
    assert len(found) == 1
    assert len(found.pop()) > 100


# --- which rules an event triggers ---------------------------------------------------------------

ERROR: JsonObject = {"type": "unavailable"}
TURN: JsonObject = {"turn": 1}
TOOL: JsonObject = {**TURN, "index": 0}
GUARD: JsonObject = {"guardrail": {"check": "input", "index": 0}}
KEY: JsonObject = {"idempotencyKey": "run-1/hold#1/model-1"}
SKILL: JsonObject = uses(pin("weigh"))
APPROVAL: JsonObject = {"skill": SKILL, "effects": ["message.send"], "arguments": {}}
BY: JsonObject = {"by": "user:kim"}
USAGE: JsonObject = {"inputTokens": 1, "outputTokens": 1}
REQUESTED: list[tuple[str, JsonObject]] = [
    ("human-task.created", {"title": "Look", "assignees": ["user:kim"]}),
    ("agent.model-call-requested", {**TURN, "attempt": 1, **KEY}),
    ("agent.tool-call-requested", {**TOOL, **KEY, "skill": SKILL, "arguments": {}}),
    ("agent.guardrail-requested", {**GUARD, **KEY, "skill": SKILL, "value": {}}),
    ("agent.approval-requested", {**TOOL, **APPROVAL}),
    (
        "subprocess.started",
        {"attempt": 1, "process": {**SKILL, "kind": "Process"}, "mode": "sync", "runId": "run-1~1"},
    ),
]
RECEIVED: list[tuple[str, JsonObject]] = [
    ("human-task.answered", {"answer": {}, **BY}),
    ("agent.model-call-completed", {**TURN, "attempt": 1, "output": {}, "usage": USAGE}),
    ("agent.model-call-failed", {**TURN, "attempt": 1, "error": ERROR}),
    ("agent.tool-call-completed", {**TOOL, "output": {}}),
    ("agent.tool-call-failed", {**TOOL, "error": ERROR}),
    ("agent.guardrail-completed", {**GUARD, "verdict": {"pass": True}}),
    ("agent.guardrail-failed", {**GUARD, "error": ERROR}),
    ("agent.approval-granted", {**TOOL, **BY}),
    ("agent.approval-denied", {**TOOL, **BY}),
    ("subprocess.completed", {"attempt": 1, "runId": "run-1~1", "output": {}}),
    ("subprocess.failed", {"attempt": 1, "runId": "run-1~1", "error": ERROR}),
]


@pytest.mark.parametrize(("kind", "members"), RECEIVED, ids=[kind for kind, _ in RECEIVED])
def test_an_answer_from_outside_is_given_to_the_kind_of_its_step(
    kind: str, members: JsonObject
) -> None:
    received: list[tuple[str, str]] = []

    def noting(reaction: Reaction, activation: Activation, event: Event) -> None:
        received.append((activation.id, event.type))
        assert len(received) == 1
        # A tool call that the interpreter rejects is recorded with a cause, and reacted to by none.
        error = core_error("tool-not-allowed")
        reaction.emit(reject_tool_call(activation.id, turn=1, index=7, error=error))

    run = holding("wait")
    run.start()
    for requested, request in REQUESTED:
        run.record(requested, cause=1, activation="hold#1", **request)
    run.kinds = Kinds([scripted("wait", scheduling, received=noting)])
    found = run.send(kind, activation="hold#1", **members)
    assert [each["type"] for each in found] == ["reject-tool-call"]
    assert received == [("hold#1", kind)]
    assert run.send(kind, activation="hold#1", **members) == []


def test_a_signal_without_an_active_wait_is_answered_by_nothing_i_wait_6() -> None:
    run = Run(process({"ask": {**HOLD, "kind": "human"}, "hold": HOLD, "done": END}))
    run.kinds = Kinds([scripted("human", scheduling)])
    run.start()
    assert run.send("signal.received", name="go") == []


def test_a_signal_and_a_new_state_need_the_kind_only_while_a_wait_is_active() -> None:
    run = holding("wait")
    run.start()
    run.kinds = Kinds([])
    run.record("signal.received", name="go")
    assert run.decide() == Unbuilt("the step kind 'wait'")
