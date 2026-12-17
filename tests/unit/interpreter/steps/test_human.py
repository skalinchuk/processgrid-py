"""The rules of the ``human`` step."""

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, graph, process

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.steps.human import is_principal

END: JsonObject = {"kind": "end", "output": "${ steps.ask.output }"}
FORM: JsonObject = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
INPUT: JsonObject = {
    "type": "object",
    "properties": {
        "by": {"type": "string"},
        "long": {"type": "string"},
        "empty": {"type": "string"},
        "n": {"type": "integer"},
    },
    "required": ["by", "long", "empty", "n"],
}
DATA: JsonObject = {"by": "user:kim", "long": "x" * 20_000, "empty": "", "n": 3}
BROKEN = "${ 'user:' + string(1 / 0) }"
OUTSIDE = "${ ['user:kim'][input.n] }"
LEADS: JsonObject = {"action": "escalate", "assignees": ["group:leads"], "timeout": "2h"}


def asking(**members: JsonValue) -> Run:
    """Return a run that asks first; its failure goes to ``rest``, which waits for a signal."""
    ask: JsonObject = {
        "kind": "human",
        "title": "Look",
        "form": FORM,
        "assignees": ["user:ada"],
        "next": "done",
        "onError": "rest",
        **members,
    }
    rest: JsonObject = {
        "kind": "wait",
        "until": {"type": "signal", "signal": "go"},
        "next": "over",
    }
    over: JsonObject = {"kind": "end", "output": "${ steps.ask.error.type }"}
    steps: JsonObject = {"ask": ask, "rest": rest, "over": over, "done": END}
    return Run(process(steps, input_type=INPUT), data=DATA, kinds=KINDS)


def scheduled(step: str = "ask", kind: str = "human") -> JsonObject:
    return command("schedule-step", activation=f"{step}#1", attempt=1, kind=kind)


def created(**members: JsonValue) -> JsonObject:
    given: JsonObject = {"title": "Look", "assignees": ["user:ada"], **members}
    return command("create-human-task", activation="ask#1", **given)


def failed(error_type: str, code: str | None = None) -> list[JsonObject]:
    error: JsonObject = {"type": error_type}
    if code is not None:
        error["payload"] = {"code": code}
    return [command("fail-step", activation="ask#1", attempt=1, error=error)]


def timer(name: str, duration: int) -> JsonObject:
    return command("start-timer", timer=f"ask#1/{name}", duration=duration)


def cancelled(name: str) -> JsonObject:
    return command("cancel-timer", timer=f"ask#1/{name}")


def timed_out(level: int) -> JsonObject:
    return command("time-out-human-task", activation="ask#1", level=level)


def completed(output: JsonValue) -> JsonObject:
    return command("complete-step", activation="ask#1", attempt=1, output=output)


# --- entry ---------------------------------------------------------------------------------------


def test_the_entry_creates_the_task_and_then_starts_its_timers_i_human_1() -> None:
    run = asking(
        title="Vial ${ input.n }", instructions="For ${ input.by }", dueIn="2h", timeout="1h"
    )
    assert run.start() == [
        scheduled(),
        created(title="Vial 3", instructions="For user:kim"),
        timer("due", 7_200_000),
        timer("deadline-0", 3_600_000),
    ]


def test_a_task_without_options_has_no_timer_and_no_instructions_i_human_1() -> None:
    assert asking().start() == [scheduled(), created()]
    assert asking(dueIn="1s").start()[2:] == [timer("due", 1000)]
    assert asking(timeout="1s").start()[2:] == [timer("deadline-0", 1000)]


def test_each_assignee_is_listed_once_where_it_is_first_i_human_1() -> None:
    assignees: list[JsonValue] = ["user:zoe", "${ input.by }", "group:a", "user:kim", "user:b"]
    again: JsonValue = "${ 'user:' + 'zoe' }"
    found = asking(assignees=[*assignees, again]).start()
    assert found[1]["assignees"] == ["user:zoe", "user:kim", "group:a", "user:b"]


@pytest.mark.parametrize(
    ("members", "code"),
    [
        ({"title": "${ string(1 / 0) }"}, "PGX301"),
        ({"instructions": "At ${ 1 / 0 }"}, "PGX301"),
        ({"assignees": ["user:ada", BROKEN]}, "PGX301"),
        # The first evaluation that fails, in the order title, instructions, assignees.
        ({"title": "At ${ 1 / 0 }", "instructions": "${ ['a'][input.n] }"}, "PGX301"),
        ({"instructions": "At ${ 1 / 0 }", "assignees": [OUTSIDE]}, "PGX301"),
        ({"assignees": [OUTSIDE, BROKEN]}, "PGX303"),
        # An evaluation that fails goes before a value that is not valid.
        ({"title": "${ input.empty }", "assignees": [BROKEN]}, "PGX301"),
        ({"assignees": ["${ input.empty }", BROKEN]}, "PGX301"),
    ],
)
def test_an_evaluation_that_fails_creates_no_task_i_human_1(members: JsonObject, code: str) -> None:
    found = asking(dueIn="1h", timeout="1h", **members).start()
    assert found == [scheduled(), *failed("expression-error", code), scheduled("rest", "wait")]


@pytest.mark.parametrize(
    "members",
    [
        {"title": "${ input.empty }"},
        {"assignees": ["user:ada", "${ input.empty }"]},
        {"assignees": ["${ 'kim' }", "user:ada"]},
        {"assignees": ["user:" + "a" * 251]},
    ],
)
def test_an_empty_title_or_an_assignee_that_is_no_principal_is_invalid_i_human_1(
    members: JsonObject,
) -> None:
    found = asking(dueIn="1h", timeout="1h", **members).start()
    assert found == [scheduled(), *failed("input-invalid"), scheduled("rest", "wait")]


def test_the_texts_of_a_task_are_within_their_bounds_i_decide_8() -> None:
    found = asking(title="${ input.long }", instructions="${ input.long }").start()
    assert found[1] == created(title="x" * 4096, instructions="x" * 16_384)
    assert asking(instructions="${ input.empty }").start()[1] == created()


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("user:kim", True),
        ("group:a", True),
        ("user:7.b_c@d+e-f", True),
        ("user:" + "a" * 250, True),
        ("user:" + "a" * 251, False),
        ("user:", False),
        ("user:-a", False),
        ("user:.a", False),
        ("user:a b", False),
        ("user:a\n", False),
        ("user:\u00e9", False),
        ("role:a", False),
        ("User:a", False),
        (" user:a", False),
        ("kim", False),
        ("", False),
    ],
)
def test_a_principal_is_a_user_or_a_group_e_id_9(value: str, valid: bool) -> None:
    assert is_principal(value) is valid


# --- the answer and the due time -----------------------------------------------------------------


def test_the_answer_completes_the_step_i_human_2() -> None:
    run = asking(dueIn="1h", timeout="2h")
    run.start()
    found = run.send("human-task.answered", activation="ask#1", by="user:ada", answer={"ok": True})
    assert found[:4] == [
        completed({"ok": True}),
        cancelled("due"),
        cancelled("deadline-0"),
        scheduled("done", "end"),
    ]
    assert found[-1] == command("complete-run", output={"ok": True})


def test_a_claim_and_a_delegation_decide_nothing_i_human_4() -> None:
    run = asking()
    run.start()
    assert run.send("human-task.claimed", activation="ask#1", by="user:ada") == []
    delegated: JsonObject = {"activation": "ask#1", "by": "user:ada", "to": "user:kim"}
    assert run.send("human-task.delegated", **delegated) == []


def test_the_due_time_marks_the_task_overdue_and_changes_nothing_else_i_human_7() -> None:
    run = asking(dueIn="1h", timeout="2h")
    run.start()
    overdue = command("mark-human-task-overdue", activation="ask#1")
    assert run.send("timer.fired", timer="ask#1/due") == [overdue]
    state = run.state().activations["ask#1"]
    assert state.task_open
    assert state.timers == ["ask#1/deadline-0"]
    found = run.send("human-task.answered", activation="ask#1", by="user:ada", answer={})
    assert found[:2] == [completed({}), cancelled("deadline-0")]


# --- the timeout ---------------------------------------------------------------------------------


@pytest.mark.parametrize("policy", [{}, {"onTimeout": {"action": "fail"}}])
def test_a_task_without_an_answer_fails_by_default_i_human_3(policy: JsonObject) -> None:
    run = asking(dueIn="2h", timeout="1h", **policy)
    run.start()
    assert run.send("timer.fired", timer="ask#1/deadline-0") == [
        timed_out(0),
        *failed("timeout"),
        cancelled("due"),
        scheduled("rest", "wait"),
    ]


def test_an_answer_of_the_manifest_completes_the_step_i_human_3() -> None:
    answer: JsonObject = {"ok": "${ input.n > 2 }"}
    run = asking(dueIn="2h", timeout="1h", onTimeout={"action": "complete", "answer": answer})
    run.start()
    found = run.send("timer.fired", timer="ask#1/deadline-0")
    assert found[:3] == [timed_out(0), completed({"ok": True}), cancelled("due")]


def test_an_answer_that_cannot_be_evaluated_fails_the_step_i_human_3() -> None:
    answer: JsonObject = {"ok": "${ 1 / 0 > 1 }"}
    run = asking(timeout="1h", onTimeout={"action": "complete", "answer": answer})
    run.start()
    assert run.send("timer.fired", timer="ask#1/deadline-0") == [
        timed_out(0),
        *failed("expression-error", "PGX301"),
        scheduled("rest", "wait"),
    ]


def test_a_task_is_escalated_once_i_human_3() -> None:
    assignees: list[JsonValue] = ["${ input.by }", "group:leads", "user:kim", "user:ada"]
    run = asking(timeout="1h", onTimeout={**LEADS, "assignees": assignees})
    run.start()
    assert run.send("timer.fired", timer="ask#1/deadline-0") == [
        command(
            "escalate-human-task",
            activation="ask#1",
            level=1,
            assignees=["user:kim", "group:leads", "user:ada"],
        ),
        timer("deadline-1", 7_200_000),
    ]
    assert run.state().activations["ask#1"].task_open
    assert run.send("timer.fired", timer="ask#1/deadline-1") == [
        timed_out(1),
        *failed("timeout"),
        scheduled("rest", "wait"),
    ]


def test_an_escalated_task_can_be_answered_i_human_2() -> None:
    run = asking(dueIn="9h", timeout="1h", onTimeout=LEADS)
    run.start()
    run.send("timer.fired", timer="ask#1/deadline-0")
    found = run.send("human-task.answered", activation="ask#1", by="user:ada", answer={})
    assert found[:3] == [completed({}), cancelled("due"), cancelled("deadline-1")]


@pytest.mark.parametrize(
    ("assignees", "error"),
    [
        (["group:leads", BROKEN], failed("expression-error", "PGX301")),
        (["${ input.empty }", BROKEN], failed("expression-error", "PGX301")),
        (["group:leads", "${ input.empty }"], failed("input-invalid")),
    ],
)
def test_an_escalation_without_valid_assignees_fails_the_step_i_human_3(
    assignees: list[JsonValue], error: list[JsonObject]
) -> None:
    run = asking(timeout="1h", onTimeout={**LEADS, "assignees": assignees})
    run.start()
    found = run.send("timer.fired", timer="ask#1/deadline-0")
    assert found == [timed_out(0), *error, scheduled("rest", "wait")]


def test_on_timeout_reads_the_state_when_the_timer_fires_i_human_3() -> None:
    """The other branch changes the state while the task is open."""
    ask: JsonObject = {
        "kind": "human",
        "title": "Look at ${ state.n }",
        "form": FORM,
        "assignees": ["user:ada"],
        "timeout": "1h",
        "next": "end",
    }
    note: JsonObject = {"kind": "set", "assign": {"n": 2}, "next": "over"}
    hold: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "note"}
    ends: JsonObject = {"kind": "end", "output": 1}
    members: JsonObject = {
        "state": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]},
        "initialState": {"n": 1},
    }
    policies: list[tuple[JsonObject, JsonObject]] = [
        (
            {**LEADS, "assignees": ["${ 'user:b' + string(state.n) }"]},
            {"type": "escalate-human-task", "level": 1, "assignees": ["user:b2"]},
        ),
        (
            {"action": "complete", "answer": "${ state.n }"},
            {"type": "complete-step", "attempt": 1, "output": 2},
        ),
    ]
    for policy, expected in policies:
        branches: JsonObject = {
            "a": graph({"ask": {**ask, "onTimeout": policy}, "end": ends}),
            "b": graph({"hold": hold, "note": note, "over": ends}),
        }
        both: JsonObject = {"kind": "parallel", "branches": branches, "next": "done"}
        done: JsonObject = {"kind": "end", "output": 1}
        run = Run(process({"both": both, "done": done}, members), kinds=KINDS)
        run.start()
        run.send("signal.received", name="go")
        found = run.send("timer.fired", timer="both#1.a/ask#1/deadline-0")
        assert {**expected, "activation": "both#1.a/ask#1"} in found


# --- cancellation and what is stale --------------------------------------------------------------


def test_a_cancelled_step_withdraws_its_task_i_human_5() -> None:
    run = asking(dueIn="1h", timeout="1h")
    run.start()
    run.send("timer.fired", timer="ask#1/due")
    assert run.send("run.cancel-requested") == [
        cancelled("deadline-0"),
        command("cancel-human-task", activation="ask#1"),
        command("cancel-step", activation="ask#1", reason="run-cancelled"),
        command("cancel-run"),
    ]


def test_what_comes_after_the_task_was_closed_is_stale_i_human_6() -> None:
    run = asking(dueIn="1h", timeout="1h")
    run.start()
    run.send("timer.fired", timer="ask#1/deadline-0")
    assert run.send("human-task.answered", activation="ask#1", by="user:ada", answer={}) == []
    assert run.send("timer.fired", timer="ask#1/due") == []
