"""The contract of ``decide``: what it returns, what it refuses, and that it is deterministic."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.unit.interpreter.runs import Run, command, process, scripted

from processgrid.core._json import JsonObject
from processgrid.core.interpreter import Kinds, Unbuilt, command_json, decide, read_history
from processgrid.core.interpreter.commands import (
    complete_run,
    schedule_step,
    start_timer,
)
from processgrid.core.interpreter.entry import enter
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry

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


def test_an_event_whose_rules_are_missing_gives_no_decision() -> None:
    run = holding("wait")
    run.start()
    run.record("run.cancel-requested")
    found = run.decide()
    assert found == Unbuilt("the reaction to run.cancel-requested")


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
