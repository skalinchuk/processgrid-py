"""The state of a run as a fold over its history."""

import pytest
from tests.unit.interpreter.runs import DIGEST, TIME, Run, graph, process

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.events import read_event
from processgrid.core.interpreter.state import (
    State,
    approval_name,
    attempt_name,
)

END: JsonObject = {"kind": "end", "output": {}}
ERROR: JsonObject = {"type": "unavailable"}
PIN: JsonObject = {
    "kind": "Skill",
    "package": "lab",
    "name": "weigh",
    "version": "1.0.0",
    "digest": DIGEST,
}
RETRIED: JsonObject = {"maxAttempts": 3}
STEPS: JsonObject = {
    "weigh": {"kind": "skill", "uses": "weigh@^1", "retry": RETRIED, "next": "each"},
    "each": {
        "kind": "map",
        "items": "${ input.vials }",
        "as": "vial",
        "body": graph(
            {"titrate": {"kind": "skill", "uses": "titrate@^1", "next": "out"}, "out": END}
        ),
        "onError": "report",
        "next": "checks",
    },
    "checks": {
        "kind": "parallel",
        "branches": {"culture": graph({"grow": END}), "ph": graph({"dip": END})},
        "next": "ask",
    },
    "ask": {"kind": "human", "title": "Look", "assignees": ["user:kim"], "next": "assay"},
    "assay": {"kind": "agent", "uses": "assayer@^1", "next": "child", "retry": RETRIED},
    "child": {"kind": "subprocess", "uses": "pack@^1", "retry": RETRIED, "next": "hold"},
    "hold": {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "note"},
    "note": {"kind": "set", "assign": {"a": 1}, "next": "done"},
    "done": END,
    "report": {"kind": "end", "fail": {"error": "lab/spilt"}},
}


def run(*, stateful: bool = False) -> Run:
    members: JsonObject = {"state": {"type": "object"}, "initialState": {"a": 0}}
    return Run(process(STEPS, members if stateful else None))


def schedule(
    to: Run, activation: str, kind: str, attempt: int = 1, *, delivered: bool = False
) -> None:
    members: JsonObject = {"invocation": {"idempotencyKey": f"run-1/{activation}"}}
    to.record(
        "step.scheduled",
        cause=1,
        activation=activation,
        attempt=attempt,
        kind=kind,
        **(members if delivered else {}),
    )


def effective(of: Run, kind: str, /, **members: JsonValue) -> bool:
    """Whether an event from outside would be effective; a stale one changes nothing."""
    state = of.state()
    before = describe(state)
    event: JsonObject = {"type": kind, "sequence": len(of.history) + 1, "time": TIME, **members}
    found = state.apply(read_event(event))
    if not found:
        assert describe(state) == before
    return found


def describe(state: State) -> str:
    """Return all that a state holds, as text."""
    activations = [
        (
            a.id,
            a.attempt,
            a.status,
            a.attempt_failed,
            a.timed_out,
            list(a.timers),
            a.task_open,
            a.child and a.child.running,
            [(name, call.result) for name, call in a.calls.items()],
        )
        for a in state.activations.values()
    ]
    scopes = [(s.id, s.status, s.results) for s in state.scopes.values()]
    return repr((state.ended, state.value, activations, scopes, state.signals, state.consumed))


# --- the run and its activations -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "members"),
    [
        ("run.completed", {"output": {}}),
        ("run.failed", {"error": ERROR}),
        ("run.cancelled", {}),
    ],
)
def test_a_run_is_running_until_a_final_event_i_state_1(kind: str, members: JsonObject) -> None:
    it = run()
    assert it.state().ended is False
    assert effective(it, "run.cancel-requested")
    assert effective(it, "signal.received", name="go")
    it.record(kind, cause=1, **members)
    assert it.state().ended
    assert not effective(it, "run.cancel-requested")
    assert not effective(it, "signal.received", name="go")


def test_an_activation_begins_with_its_schedule_i_state_2() -> None:
    it = run()
    assert it.state().activations == {}
    assert it.state().root.active is None
    schedule(it, "weigh#1", "skill", delivered=True)
    state = it.state()
    found = state.activations["weigh#1"]
    assert (found.id, found.kind, found.step.id) == ("weigh#1", "skill", "weigh")
    assert (found.attempt, found.status, found.active) == (1, "active", True)
    assert (found.delivered, found.attempt_failed, found.timed_out) == (True, False, False)
    assert found.scope is state.root is state.scopes[""]
    assert found.scheduled.sequence == 2
    assert state.root.active is found
    assert state.root.visits == {"weigh": 1}
    assert state.active("skill") == [found]
    assert state.active("map") == []


def test_an_activation_ends_by_completing_or_being_cancelled_i_state_2() -> None:
    ends: list[tuple[str, JsonObject, str]] = [
        ("step.completed", {"attempt": 1, "output": 2}, "completed"),
        ("step.cancelled", {"cause": 1, "reason": "join"}, "cancelled"),
    ]
    for kind, members, status in ends:
        it = run()
        schedule(it, "weigh#1", "skill", delivered=True)
        it.record(kind, activation="weigh#1", **members)
        state = it.state()
        assert state.activations["weigh#1"].status == status
        assert state.root.active is None
        assert state.active("skill") == []


def failed(attempt: int = 1, *, timeout: bool = False, delivered: bool = True) -> Run:
    it = run()
    for number in range(1, attempt + 1):
        schedule(it, "weigh#1", "skill", number, delivered=delivered)
    if timeout:
        it.record("timer.started", cause=1, timer="weigh#1/timeout", duration=5, fireAt=TIME)
        it.record("timer.fired", timer="weigh#1/timeout")
    it.record("step.failed", activation="weigh#1", attempt=attempt, error=ERROR)
    return it


def test_a_retried_activation_stays_active_i_state_2_i_retry_2() -> None:
    it = failed()
    found = it.state().activations["weigh#1"]
    assert (found.active, found.attempt_failed, found.scope.status) == (True, True, "active")
    assert found.scope.results == {}
    it.record(
        "step.retry-scheduled",
        cause=3,
        activation="weigh#1",
        attempt=2,
        delay=5,
        timer="weigh#1/retry-2",
        fireAt=TIME,
    )
    assert it.state().activations["weigh#1"].timers == ["weigh#1/retry-2"]
    it.record("timer.fired", timer="weigh#1/retry-2")
    schedule(it, "weigh#1", "skill", 2, delivered=True)
    found = it.state().activations["weigh#1"]
    assert (found.attempt, found.attempt_failed, found.timers) == (2, False, [])
    assert found.scheduled.sequence == 2
    assert found.scope.visits == {"weigh": 1}


@pytest.mark.parametrize(
    "it",
    [failed(3), failed(timeout=True), failed(delivered=False)],
    ids=["last-attempt", "timeout", "entry"],
)
def test_a_failure_that_is_not_retried_is_final_i_state_2_i_retry_2(it: Run) -> None:
    found = it.state().activations["weigh#1"]
    assert (found.status, found.scope.status) == ("failed", "failed")
    assert found.scope.results == {"weigh": {"error": ERROR}}


def test_only_the_timeout_of_the_step_makes_a_failure_final_i_retry_2() -> None:
    it = run()
    schedule(it, "child#1", "subprocess", delivered=True)
    for purpose in ("wait", "timeout"):
        it.record("timer.started", cause=1, timer=f"child#1/{purpose}", duration=5, fireAt=TIME)
    it.record("timer.fired", timer="child#1/wait")
    it.record("timer.cancelled", cause=1, timer="child#1/timeout")
    it.record("step.failed", cause=1, activation="child#1", attempt=1, error=ERROR)
    assert it.state().activations["child#1"].active


# --- scope instances -----------------------------------------------------------------------------


def mapped() -> Run:
    it = run()
    schedule(it, "each#1", "map")
    it.record("map.started", cause=1, activation="each#1", items=["v0", "v1", "v2"])
    for index in (1, 0):
        schedule(it, f"each#1[{index}]/titrate#1", "skill", delivered=True)
    return it


def test_a_scope_instance_begins_with_its_first_step_i_state_3() -> None:
    state = mapped().state()
    each = state.activations["each#1"]
    assert each.items == ("v0", "v1", "v2")
    assert [s.id for s in each.scopes] == ["each#1[1]", "each#1[0]"]
    assert list(state.scopes) == ["", "each#1[1]", "each#1[0]"]
    first = state.scope("each#1[0]")
    assert first is state.scopes["each#1[0]"] is each.scopes[1]
    assert (first.holder, first.index, first.branch) == (each, 0, None)
    assert (first.status, first.active) == ("active", state.activations["each#1[0]/titrate#1"])
    assert state.root.active is each
    later = state.scope("each#1[2]")
    assert (later.id, later.holder, later.index, later.branch) == ("each#1[2]", each, 2, None)
    assert (later.active, later.visits) == (None, {})
    assert "each#1[2]" not in state.scopes
    assert state.scope("") is state.root
    assert state.root.holder is None


def test_a_branch_is_a_scope_instance_i_state_3() -> None:
    it = run()
    schedule(it, "checks#1", "parallel")
    it.record("parallel.started", cause=1, activation="checks#1", branches=["culture", "ph"])
    schedule(it, "checks#1.ph/dip#1", "end")
    state = it.state()
    assert state.activations["checks#1"].branches == ("culture", "ph")
    ph = state.scopes["checks#1.ph"]
    assert (ph.index, ph.branch, ph.status, ph.output) == (None, "ph", "active", ABSENT)


def test_a_scope_instance_ends_with_its_last_step_i_state_3() -> None:
    it = mapped()
    it.record("step.completed", activation="each#1[1]/titrate#1", attempt=1, output=7)
    assert it.state().scopes["each#1[1]"].status == "active"
    schedule(it, "each#1[1]/out#1", "end")
    it.record("step.completed", cause=1, activation="each#1[1]/out#1", attempt=1, output=None)
    it.record("step.failed", activation="each#1[0]/titrate#1", attempt=1, error=ERROR)
    state = it.state()
    assert (state.scopes["each#1[1]"].status, state.scopes["each#1[1]"].output) == (
        "completed",
        None,
    )
    assert (state.scopes["each#1[0]"].status, state.scopes["each#1[0]"].output) == (
        "failed",
        ABSENT,
    )
    assert state.root.status == "active"


def test_a_scope_instance_runs_until_its_end_is_reacted_to_i_state_3() -> None:
    it = mapped()
    schedule(it, "each#1[1]/out#1", "end")
    it.record("step.completed", cause=1, activation="each#1[1]/out#1", attempt=1, output=7)
    last = len(it.history)
    state = it.state(reacted=last - 1)
    inner = state.scopes["each#1[1]"]
    assert (inner.status, inner.output, inner.active) == ("active", ABSENT, None)
    state.react_to(last)
    assert (inner.status, inner.output) == ("completed", 7)
    # The history says that it was reacted to: by the cause of a command, or by what came from
    # outside, effective or not, after it.
    after: list[tuple[str, JsonObject, str]] = [
        ("timer.started", {"cause": last - 1, "timer": "each#1/timeout", "fireAt": TIME}, "active"),
        ("timer.started", {"cause": last, "timer": "each#1/timeout", "fireAt": TIME}, "completed"),
        ("signal.received", {"name": "go"}, "completed"),
        ("timer.fired", {"timer": "each#1/due"}, "completed"),
    ]
    for kind, members, status in after:
        it.record(kind, **members)
        assert it.state(reacted=0).scopes["each#1[1]"].status == status
        it.history.pop()


@pytest.mark.parametrize(
    ("kind", "members"),
    [
        ("step.completed", {"attempt": 1, "output": []}),
        ("step.failed", {"attempt": 1, "error": ERROR}),
        ("step.cancelled", {"reason": "run-cancelled"}),
    ],
)
def test_the_end_of_a_map_cancels_the_items_that_run_i_state_3(
    kind: str, members: JsonObject
) -> None:
    it = mapped()
    schedule(it, "each#1[1]/out#1", "end")
    it.record("step.completed", cause=1, activation="each#1[1]/out#1", attempt=1, output=7)
    it.record("step.failed", cause=1, activation="each#1[0]/titrate#1", attempt=1, error=ERROR)
    queued = len(it.history) - 1
    it.record(kind, cause=queued, activation="each#1", **members)
    scopes = it.state().scopes
    assert [scopes[f"each#1[{index}]"].status for index in (1, 0)] == ["completed", "cancelled"]
    assert [scopes[f"each#1[{index}]"].output for index in (1, 0)] == [7, ABSENT]


def test_a_scope_instance_is_cancelled_with_its_activation_i_state_3() -> None:
    it = mapped()
    it.record("step.cancelled", cause=1, activation="each#1[0]/titrate#1", reason="join")
    state = it.state()
    assert [s.status for s in state.scopes.values()] == ["active", "active", "cancelled"]


def test_a_failure_that_a_step_handles_does_not_end_the_scope_instance() -> None:
    it = run()
    schedule(it, "each#1", "map")
    it.record("step.failed", cause=1, activation="each#1", attempt=1, error=ERROR)
    state = it.state()
    assert (state.activations["each#1"].status, state.root.status) == ("failed", "active")
    schedule(it, "report#1", "end")
    it.record("step.failed", cause=1, activation="report#1", attempt=1, error=ERROR)
    assert it.state().root.status == "failed"


# --- what is outstanding -------------------------------------------------------------------------


def test_a_result_is_effective_for_the_running_attempt_i_state_4() -> None:
    def results(of: Run, attempt: int) -> set[bool]:
        on: JsonObject = {"activation": "weigh#1", "attempt": attempt}
        return {
            effective(of, "step.completed", **on),
            effective(of, "step.failed", **on, error=ERROR),
        }

    it = run()
    assert results(it, 1) == {False}
    schedule(it, "weigh#1", "skill", delivered=True)
    assert (results(it, 1), results(it, 2)) == ({True}, {False})
    it.record("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    assert results(it, 1) == {False}
    schedule(it, "weigh#1", "skill", 2, delivered=True)
    assert (results(it, 1), results(it, 2)) == ({False}, {True})
    it.record("step.completed", activation="weigh#1", attempt=2)
    assert results(it, 2) == {False}


def test_a_timer_runs_until_it_fires_or_is_cancelled_i_state_4_i_state_5() -> None:
    ends: list[tuple[str, JsonObject]] = [("timer.fired", {}), ("timer.cancelled", {"cause": 1})]
    for kind, members in ends:
        it = run()
        assert not effective(it, "timer.fired", timer="weigh#1/timeout")
        schedule(it, "weigh#1", "skill")
        assert not effective(it, "timer.fired", timer="weigh#1/timeout")
        for purpose in ("wait", "timeout", "due"):
            it.record("timer.started", cause=1, timer=f"weigh#1/{purpose}", duration=5, fireAt=TIME)
        assert it.state().activations["weigh#1"].timers == [
            "weigh#1/wait",
            "weigh#1/timeout",
            "weigh#1/due",
        ]
        assert effective(it, "timer.fired", timer="weigh#1/timeout")
        it.record(kind, timer="weigh#1/timeout", **members)
        found = it.state().activations["weigh#1"]
        assert found.timers == ["weigh#1/wait", "weigh#1/due"]
        assert found.timed_out is (kind == "timer.fired")
        assert not effective(it, "timer.fired", timer="weigh#1/timeout")


def test_the_timers_of_an_inner_activation_are_its_own_i_state_5() -> None:
    it = mapped()
    it.record(
        "timer.started", cause=1, timer="each#1[0]/titrate#1/timeout", duration=5, fireAt=TIME
    )
    state = it.state()
    assert state.activations["each#1"].timers == []
    assert state.activations["each#1[0]/titrate#1"].timers == ["each#1[0]/titrate#1/timeout"]


def test_a_signal_is_kept_until_a_wait_step_consumes_it_i_state_4() -> None:
    it = run()
    it.record("signal.received", name="go")
    it.record("signal.received", name="go", payload=1)
    schedule(it, "hold#1", "wait")
    it.record("step.completed", cause=1, activation="hold#1", attempt=1, output={}, signal=2)
    state = it.state()
    assert [signal.sequence for signal in state.signals] == [2, 3]
    assert state.consumed == {2}


@pytest.mark.parametrize(
    ("kind", "members"),
    [
        ("human-task.answered", {"answer": {}, "by": "user:kim"}),
        ("human-task.timed-out", {"cause": 1, "level": 0}),
        ("human-task.cancelled", {"cause": 1}),
    ],
)
def test_a_task_is_open_until_it_is_closed_i_state_6(kind: str, members: JsonObject) -> None:
    answer: JsonObject = {"activation": "ask#1", "answer": {}, "by": "user:kim"}
    it = run()
    assert not effective(it, "human-task.answered", **answer)
    schedule(it, "ask#1", "human")
    assert not effective(it, "human-task.answered", **answer)
    it.record("human-task.created", cause=1, activation="ask#1", title="A", assignees=["user:kim"])
    assert it.state().activations["ask#1"].task_open
    assert effective(it, "human-task.answered", **answer)
    it.record(kind, activation="ask#1", **members)
    assert it.state().activations["ask#1"].task_open is False
    assert not effective(it, "human-task.answered", **answer)


def test_the_task_of_an_activation_that_ended_is_not_answered_i_state_4() -> None:
    it = run()
    schedule(it, "ask#1", "human")
    it.record("human-task.created", cause=1, activation="ask#1", title="A", assignees=["user:kim"])
    it.record("step.cancelled", cause=1, activation="ask#1", reason="timeout")
    assert not effective(it, "human-task.answered", activation="ask#1", answer={}, by="user:kim")


def child(of: Run, attempt: int = 1, mode: str = "sync") -> None:
    schedule(of, "child#1", "subprocess", attempt)
    of.record(
        "subprocess.started",
        cause=1,
        activation="child#1",
        attempt=attempt,
        process={**PIN, "kind": "Process"},
        mode=mode,
        runId=f"run-1~{attempt}",
    )


@pytest.mark.parametrize(
    ("kind", "members"),
    [
        ("subprocess.completed", {"output": {}}),
        ("subprocess.failed", {"error": ERROR}),
        ("subprocess.cancel-requested", {"cause": 1}),
    ],
)
def test_a_child_run_is_running_until_it_ends_i_state_7(kind: str, members: JsonObject) -> None:
    def ends(of: Run, attempt: int = 1) -> set[bool]:
        on: JsonObject = {"activation": "child#1", "attempt": attempt, "runId": "run-1~1"}
        return {
            effective(of, "subprocess.completed", **on, output={}),
            effective(of, "subprocess.failed", **on, error=ERROR),
        }

    it = run()
    assert it.state().next_child == "run-1~1"
    assert ends(it) == {False}
    schedule(it, "child#1", "subprocess")
    assert ends(it) == {False}
    it = run()
    child(it)
    state = it.state()
    found = state.activations["child#1"].child
    assert found is not None
    assert (found.run, found.attempt, found.running) == ("run-1~1", 1, True)
    assert state.next_child == "run-1~2"
    assert (ends(it), ends(it, 2)) == ({True}, {False})
    it.record(kind, activation="child#1", attempt=1, runId="run-1~1", **members)
    found = it.state().activations["child#1"].child
    assert found is not None
    assert found.running is False
    assert ends(it) == {False}


def test_an_attempt_whose_child_run_started_was_delivered_i_retry_2() -> None:
    it = run()
    child(it)
    it.record("step.failed", cause=1, activation="child#1", attempt=1, error=ERROR)
    assert it.state().activations["child#1"].active
    # The next attempt fails before its child run is started.
    schedule(it, "child#1", "subprocess", 2)
    it.record("step.failed", cause=1, activation="child#1", attempt=2, error=ERROR)
    assert it.state().activations["child#1"].status == "failed"


def test_the_child_runs_of_a_run_are_counted_e_id_2() -> None:
    it = run()
    for attempt in (1, 2, 3):
        assert it.state().next_child == f"run-1~{attempt}"
        child(it, attempt)
    assert it.state().next_child == "run-1~4"


def test_a_detached_child_run_is_not_waited_for_i_state_7() -> None:
    it = run()
    child(it, mode="detached")
    found = it.state().activations["child#1"].child
    assert found is not None
    assert not found.running


USAGE: JsonObject = {"inputTokens": 1, "outputTokens": 1}
CALL: JsonObject = {"activation": "assay#1"}
TURN: JsonObject = {"turn": 2}
TOOL: JsonObject = {**TURN, "index": 0}
GUARD: JsonObject = {"guardrail": {"check": "input", "index": 0}}
KEY: JsonObject = {"idempotencyKey": "run-1/assay#1/model-2"}
APPROVAL: JsonObject = {"skill": PIN, "effects": ["message.send"], "arguments": {}}
SKILL_CALL: JsonObject = {**KEY, "skill": PIN}
REQUESTS: dict[str, tuple[str, JsonObject, list[tuple[str, JsonObject]]]] = {
    attempt_name(2, 1): (
        "agent.model-call-requested",
        {**TURN, "attempt": 1, **KEY},
        [
            (
                "agent.model-call-completed",
                {
                    **TURN,
                    "attempt": 1,
                    "output": {},
                    "usage": {"inputTokens": 1, "outputTokens": 1},
                },
            ),
            ("agent.model-call-failed", {**TURN, "attempt": 1, "error": ERROR}),
        ],
    ),
    "tool-2.0": (
        "agent.tool-call-requested",
        {**TOOL, **SKILL_CALL, "arguments": {}},
        [
            ("agent.tool-call-completed", {**TOOL, "output": {}}),
            ("agent.tool-call-failed", {**TOOL, "error": ERROR}),
        ],
    ),
    "guardrail-input-0": (
        "agent.guardrail-requested",
        {**GUARD, **SKILL_CALL, "value": {}},
        [
            ("agent.guardrail-completed", {**GUARD, "verdict": {"pass": True}}),
            ("agent.guardrail-failed", {**GUARD, "error": ERROR}),
        ],
    ),
    approval_name("tool-2.0"): (
        "agent.approval-requested",
        {**TOOL, **APPROVAL},
        [
            ("agent.approval-granted", {**TOOL, "by": "user:kim"}),
            ("agent.approval-denied", {**TOOL, "by": "user:kim"}),
        ],
    ),
    approval_name("guardrail-input-0"): (
        "agent.approval-requested",
        {**GUARD, **APPROVAL},
        [
            ("agent.approval-granted", {**GUARD, "by": "user:kim"}),
            ("agent.approval-denied", {**GUARD, "by": "user:kim"}),
        ],
    ),
}


@pytest.mark.parametrize("name", REQUESTS)
def test_a_call_of_an_agent_is_answered_once_i_state_4(name: str) -> None:
    kind, request, answers = REQUESTS[name]
    for answer, members in answers:
        it = run()
        assert not effective(it, answer, **CALL, **members)
        schedule(it, "assay#1", "agent")
        # What was asked for is told apart from every other call.
        for other in REQUESTS:
            if other != name:
                it.record(REQUESTS[other][0], cause=1, **CALL, **REQUESTS[other][1])
        assert not effective(it, answer, **CALL, **members)
        it.record(kind, cause=1, **CALL, **request)
        call = it.state().activations["assay#1"].calls[name]
        assert call.request is not None
        assert (call.request.type, call.result) == (kind, None)
        assert effective(it, answer, **CALL, **members)
        it.record(answer, **CALL, **members)
        call = it.state().activations["assay#1"].calls[name]
        assert call.request is not None
        assert call.result is not None
        assert call.result.type == answer
        for again, others in answers:
            assert not effective(it, again, **CALL, **others)


@pytest.mark.parametrize("name", REQUESTS)
def test_a_call_of_an_agent_that_ended_is_not_answered_i_state_4(name: str) -> None:
    kind, request, answers = REQUESTS[name]
    it = run()
    schedule(it, "assay#1", "agent")
    it.record(kind, cause=1, **CALL, **request)
    it.record("step.cancelled", cause=1, activation="assay#1", reason="timeout")
    assert [effective(it, answer, **CALL, **members) for answer, members in answers] == [
        False,
        False,
    ]


def test_a_rejected_tool_call_has_a_result_without_a_request() -> None:
    it = run()
    schedule(it, "assay#1", "agent")
    it.record("agent.tool-call-failed", cause=1, **CALL, **TOOL, error=ERROR)
    call = it.state().activations["assay#1"].calls["tool-2.0"]
    assert call.request is None
    assert call.result is not None
    assert not effective(it, "agent.tool-call-completed", **CALL, **TOOL, output={})


def test_an_agent_step_is_not_retried_i_retry_1() -> None:
    it = run()
    schedule(it, "assay#1", "agent")
    it.record("agent.model-call-requested", cause=1, **CALL, **REQUESTS[attempt_name(2, 1)][1])
    it.record("step.failed", cause=1, activation="assay#1", attempt=1, error=ERROR)
    assert it.state().activations["assay#1"].status == "failed"


def test_an_event_that_no_rule_reads_changes_nothing_i_state_4() -> None:
    it = run()
    schedule(it, "ask#1", "human")
    it.record("human-task.created", cause=1, activation="ask#1", title="A", assignees=["user:kim"])
    before = describe(it.state())
    assert effective(it, "step.started", activation="ask#1", attempt=1)
    it.record("human-task.claimed", activation="ask#1", by="user:kim")
    it.record("human-task.overdue", cause=1, activation="ask#1")
    assert describe(it.state()) == before


# --- the values of the scopes --------------------------------------------------------------------


def test_the_state_of_the_run_is_the_last_that_a_step_left_i_state_8() -> None:
    assert run().state().value is ABSENT
    it = run(stateful=True)
    assert it.state().value == {"a": 0}
    schedule(it, "note#1", "set")
    it.record("step.completed", cause=1, activation="note#1", attempt=1, state={"a": 1})
    assert it.state().value == {"a": 1}
    assert it.state().root.results == {}
    schedule(it, "note#2", "set")
    it.record("step.completed", cause=1, activation="note#2", attempt=1)
    assert it.state().value == {"a": 1}


def test_a_step_is_read_from_its_latest_activation_in_the_nearest_scope_i_state_8() -> None:
    it = mapped()
    it.record("step.completed", activation="each#1[0]/titrate#1", attempt=1, output=None)
    state = it.state()
    inner, other = state.scopes["each#1[0]"], state.scopes["each#1[1]"]
    assert state.result(inner, "titrate") == {"output": None}
    assert state.result(other, "titrate") is None
    assert state.result(state.root, "titrate") is None

    it = run()
    for visit, outcome in [(1, "output"), (2, "error")]:
        schedule(it, f"weigh#{visit}", "skill")
        if outcome == "output":
            it.record("step.completed", activation="weigh#1", attempt=1, output=7)
            assert it.state().result(it.state().root, "weigh") == {"output": 7}
        else:
            it.record("step.failed", activation="weigh#2", attempt=1, error=ERROR)
    schedule(it, "each#1", "map")
    it.record("map.started", cause=1, activation="each#1", items=["v0"])
    state = it.state()
    # An item reads the steps of the graph around it.
    assert state.result(state.scope("each#1[0]"), "weigh") == {"error": ERROR}
    assert state.result(state.root, "weigh") == {"error": ERROR}
    assert state.root.visits == {"weigh": 2, "each": 1}
