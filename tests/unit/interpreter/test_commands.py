"""Commands as typed values: what each function makes, and the event that each command records."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.runs import DIGEST, TIME, check

from processgrid.core._json import JsonObject
from processgrid.core.interpreter import commands as c
from processgrid.core.interpreter.events import RunError, RunGuardrail, RunPin, event_json

A = "weigh#1"
KEY = "run-1/weigh#1"
PIN = RunPin(kind="Skill", package="lab", name="weigh", version="1.0.0", digest=DIGEST)
PINNED: JsonObject = {
    "kind": "Skill",
    "package": "lab",
    "name": "weigh",
    "version": "1.0.0",
    "digest": DIGEST,
}
PROCESS = PIN.model_copy(update={"kind": "Process"})
ERROR = RunError(type="timeout")
GUARD = RunGuardrail(check="input", index=0)
VALUE: JsonObject = {"grams": Decimal("1.50")}


def cases() -> list[tuple[c.Command, str, JsonObject]]:
    """Return a command of every function, the event it records and its members."""
    return [
        (
            c.schedule_step(A, "skill", attempt=2, uses=PIN, input=VALUE, key=KEY),
            "step.scheduled",
            {
                "type": "schedule-step",
                "activation": A,
                "attempt": 2,
                "kind": "skill",
                "uses": PINNED,
                "input": VALUE,
                "invocation": {"idempotencyKey": KEY},
            },
        ),
        (
            c.schedule_step(A, "set"),
            "step.scheduled",
            {"type": "schedule-step", "activation": A, "attempt": 1, "kind": "set"},
        ),
        (
            c.complete_step(A, attempt=2, output=None, state=VALUE, next="pack", signal=4),
            "step.completed",
            {
                "type": "complete-step",
                "activation": A,
                "attempt": 2,
                "output": None,
                "state": VALUE,
                "next": "pack",
                "signal": 4,
            },
        ),
        (
            c.complete_step(A),
            "step.completed",
            {"type": "complete-step", "activation": A, "attempt": 1},
        ),
        (
            c.fail_step(A, ERROR, attempt=3),
            "step.failed",
            {"type": "fail-step", "activation": A, "attempt": 3, "error": {"type": "timeout"}},
        ),
        (
            c.fail_step(A, RunError(type="lab/spilt", message="Spilt.", payload=None)),
            "step.failed",
            {
                "type": "fail-step",
                "activation": A,
                "attempt": 1,
                "error": {"type": "lab/spilt", "message": "Spilt.", "payload": None},
            },
        ),
        (
            c.schedule_retry(A, 2, delay=500, timer=f"{A}/retry-2"),
            "step.retry-scheduled",
            {
                "type": "schedule-retry",
                "activation": A,
                "attempt": 2,
                "delay": 500,
                "timer": f"{A}/retry-2",
            },
        ),
        (
            c.schedule_retry(A, 2, delay=0, timer=f"{A}/model-3/retry-2", turn=3),
            "step.retry-scheduled",
            {
                "type": "schedule-retry",
                "activation": A,
                "attempt": 2,
                "turn": 3,
                "delay": 0,
                "timer": f"{A}/model-3/retry-2",
            },
        ),
        (
            c.cancel_step(A, "join"),
            "step.cancelled",
            {"type": "cancel-step", "activation": A, "reason": "join"},
        ),
        (
            c.start_timer(f"{A}/wait", duration=1000),
            "timer.started",
            {"type": "start-timer", "timer": f"{A}/wait", "duration": 1000},
        ),
        (
            c.start_timer_at(f"{A}/wait", at=TIME),
            "timer.started",
            {"type": "start-timer", "timer": f"{A}/wait", "at": TIME},
        ),
        (
            c.cancel_timer(f"{A}/wait"),
            "timer.cancelled",
            {"type": "cancel-timer", "timer": f"{A}/wait"},
        ),
        (
            c.call_model(A, turn=2, attempt=3, key=f"{KEY}/model-2"),
            "agent.model-call-requested",
            {
                "type": "call-model",
                "activation": A,
                "turn": 2,
                "attempt": 3,
                "idempotencyKey": f"{KEY}/model-2",
            },
        ),
        (
            c.call_tool(A, turn=2, index=1, skill=PIN, arguments=VALUE, key=f"{KEY}/tool-2.1"),
            "agent.tool-call-requested",
            {
                "type": "call-tool",
                "activation": A,
                "turn": 2,
                "index": 1,
                "skill": PINNED,
                "arguments": VALUE,
                "idempotencyKey": f"{KEY}/tool-2.1",
            },
        ),
        (
            c.reject_tool_call(A, turn=2, index=1, error=ERROR),
            "agent.tool-call-failed",
            {
                "type": "reject-tool-call",
                "activation": A,
                "turn": 2,
                "index": 1,
                "error": {"type": "timeout"},
            },
        ),
        (
            c.request_tool_approval(
                A, turn=2, index=1, skill=PIN, effects=["message.send"], arguments=VALUE
            ),
            "agent.approval-requested",
            {
                "type": "request-approval",
                "activation": A,
                "turn": 2,
                "index": 1,
                "skill": PINNED,
                "effects": ["message.send"],
                "arguments": VALUE,
            },
        ),
        (
            c.request_guardrail_approval(
                A, guardrail=GUARD, skill=PIN, effects=["message.send"], arguments=VALUE
            ),
            "agent.approval-requested",
            {
                "type": "request-approval",
                "activation": A,
                "guardrail": {"check": "input", "index": 0},
                "skill": PINNED,
                "effects": ["message.send"],
                "arguments": VALUE,
            },
        ),
        (
            c.call_guardrail(
                A, guardrail=GUARD, skill=PIN, value=VALUE, key=f"{KEY}/guardrail-input-0"
            ),
            "agent.guardrail-requested",
            {
                "type": "call-guardrail",
                "activation": A,
                "guardrail": {"check": "input", "index": 0},
                "skill": PINNED,
                "value": VALUE,
                "idempotencyKey": f"{KEY}/guardrail-input-0",
            },
        ),
        (
            c.start_map(A, [1, None], concurrency=2),
            "map.started",
            {"type": "start-map", "activation": A, "items": [1, None], "concurrency": 2},
        ),
        (
            c.start_map(A, []),
            "map.started",
            {"type": "start-map", "activation": A, "items": []},
        ),
        (
            c.join_map(A, completed=3, failed=1, cancelled=2),
            "map.joined",
            {"type": "join-map", "activation": A, "completed": 3, "failed": 1, "cancelled": 2},
        ),
        (
            c.start_parallel(A, ["culture", "ph"]),
            "parallel.started",
            {"type": "start-parallel", "activation": A, "branches": ["culture", "ph"]},
        ),
        (
            c.join_parallel(A, "first", completed=["a"], failed=["b"], cancelled=["c"]),
            "parallel.joined",
            {
                "type": "join-parallel",
                "activation": A,
                "join": "first",
                "completed": ["a"],
                "failed": ["b"],
                "cancelled": ["c"],
            },
        ),
        (
            c.cancel_subprocess(A, attempt=2, run="run-1~1"),
            "subprocess.cancel-requested",
            {"type": "cancel-subprocess", "activation": A, "attempt": 2, "runId": "run-1~1"},
        ),
        (
            c.create_human_task(A, title="Check", assignees=["user:kim"], instructions="Look."),
            "human-task.created",
            {
                "type": "create-human-task",
                "activation": A,
                "title": "Check",
                "instructions": "Look.",
                "assignees": ["user:kim"],
            },
        ),
        (
            c.create_human_task(A, title="Check", assignees=["user:kim"]),
            "human-task.created",
            {
                "type": "create-human-task",
                "activation": A,
                "title": "Check",
                "assignees": ["user:kim"],
            },
        ),
        (
            c.mark_human_task_overdue(A),
            "human-task.overdue",
            {"type": "mark-human-task-overdue", "activation": A},
        ),
        (
            c.escalate_human_task(A, level=1, assignees=["group:leads"]),
            "human-task.escalated",
            {
                "type": "escalate-human-task",
                "activation": A,
                "level": 1,
                "assignees": ["group:leads"],
            },
        ),
        (
            c.time_out_human_task(A, level=1),
            "human-task.timed-out",
            {"type": "time-out-human-task", "activation": A, "level": 1},
        ),
        (
            c.cancel_human_task(A),
            "human-task.cancelled",
            {"type": "cancel-human-task", "activation": A},
        ),
        (c.complete_run(None), "run.completed", {"type": "complete-run", "output": None}),
        (c.fail_run(ERROR), "run.failed", {"type": "fail-run", "error": {"type": "timeout"}}),
        (
            c.cancel_run("Withdrawn."),
            "run.cancelled",
            {"type": "cancel-run", "reason": "Withdrawn."},
        ),
        (c.cancel_run(), "run.cancelled", {"type": "cancel-run"}),
    ]


def test_a_command_has_the_members_given_and_records_its_event() -> None:
    for made, event, expected in cases():
        assert c.command_json(made) == {**expected, "cause": c.NO_CAUSE}
        caused = c.caused(made, 7)
        data = check(c.command_json(caused), "command")
        assert data == {**expected, "cause": 7}
        assert c.read_command(data) == caused
        engine: JsonObject = {"type": event, "sequence": 9, "time": ""}
        if made.type in ("start-timer", "schedule-retry"):
            engine["fireAt"] = ""
        assert event_json(c.recorded(caused, 9)) == {**data, **engine}


@pytest.mark.parametrize("mode", ["sync", "detached"])
def test_a_child_run_records_its_input_itself(mode: str) -> None:
    detached = mode == "detached"
    made = c.start_subprocess(
        A,
        process=PROCESS,
        mode="detached" if detached else "sync",
        run="run-1~1",
        input=VALUE,
        attempt=2,
    )
    expected: JsonObject = {
        "type": "start-subprocess",
        "cause": 3,
        "activation": A,
        "attempt": 2,
        "process": {**PINNED, "kind": "Process"},
        "mode": mode,
        "runId": "run-1~1",
        "input": VALUE,
    }
    caused = c.caused(made, 3)
    assert check(c.command_json(caused), "command") == expected
    event = {name: expected[name] for name in expected if name != "input"}
    recorded: JsonObject = {**event, "type": "subprocess.started", "sequence": 4, "time": ""}
    assert event_json(c.recorded(caused, 4)) == recorded


def test_an_attempt_is_the_first_unless_it_is_given() -> None:
    made = c.start_subprocess(A, process=PROCESS, mode="sync", run="run-1~1", input={})
    assert c.command_json(made)["attempt"] == 1


def test_every_type_of_command_has_a_function_and_an_event() -> None:
    made = {command.type for command, _, _ in cases()} | {"start-subprocess"}
    assert made == set(c.EVENT_OF)
