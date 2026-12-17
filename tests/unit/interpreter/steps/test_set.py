"""The ``set`` step."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.runs import Run, command, pin, process, skill

from processgrid.core._json import JsonObject

SCHEDULED = command("schedule-step", activation="note#1", attempt=1, kind="set")
STATE: JsonObject = {
    "type": "object",
    "properties": {
        "n": {"type": "integer"},
        "m": {"type": "integer"},
        "grams": {"type": "number", "maximum": 10},
        "note": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "by": {"type": "string"}},
        },
    },
    "required": ["n"],
}
INPUT: JsonObject = {
    "type": "object",
    "properties": {"by": {"type": "string"}, "count": {"type": "integer"}},
}


def noting(
    assign: JsonObject, *, initial: JsonObject | None = None, data: JsonObject | None = None
) -> Run:
    """Return a run of one ``set`` step, and of an ``end`` step that gives the state's ``n``."""
    steps: JsonObject = {
        "note": {"kind": "set", "assign": assign, "next": "done"},
        "done": {"kind": "end", "output": "${ state.n }"},
    }
    members: JsonObject = {"state": STATE, "initialState": initial or {"n": 1}}
    return Run(process(steps, members, input_type=INPUT), data=data)


@pytest.mark.parametrize(
    ("assign", "state"),
    [
        # A member that the state has is replaced, one that it does not have is added.
        ({"n": "${ state.n + 1 }"}, {"n": 2}),
        ({"m": 5}, {"n": 1, "m": 5}),
        # Every expression reads the state before the step.
        ({"n": "${ state.n + 1 }", "m": "${ state.n }"}, {"n": 2, "m": 1}),
        # A member is replaced whole, and numbers stay exact.
        ({"note": {"by": "kim"}}, {"n": 1, "note": {"by": "kim"}}),
        ({"grams": Decimal("0.10")}, {"n": 1, "grams": Decimal("0.10")}),
        ({}, {"n": 1}),
    ],
)
def test_a_set_step_records_the_new_state_i_set_1(assign: JsonObject, state: JsonObject) -> None:
    run = noting(assign)
    assert run.start() == [
        SCHEDULED,
        command("complete-step", activation="note#1", attempt=1, state=state),
        command("schedule-step", activation="done#1", attempt=1, kind="end"),
        command("complete-step", activation="done#1", attempt=1, output=state["n"]),
        command("complete-run", output=state["n"]),
    ]
    assert run.state().value == state


def test_a_member_is_replaced_and_not_merged_i_set_1() -> None:
    run = noting({"note": {"by": "kim"}}, initial={"n": 1, "note": {"text": "dry", "by": "lee"}})
    assert run.start()[1]["state"] == {"n": 1, "note": {"by": "kim"}}


@pytest.mark.parametrize("initial", [{"n": 1}, {"n": 1, "m": 4}])
def test_an_absent_value_assigns_nothing_i_set_1(initial: JsonObject) -> None:
    assign: JsonObject = {"m": "${ input.count }", "n": 2, "note": {"by": "${ input.by }"}}
    run = noting(assign, initial=initial)
    assert run.start()[1]["state"] == {**initial, "n": 2, "note": {}}
    run = noting(assign, initial=initial, data={"by": "kim", "count": 7})
    assert run.start()[1]["state"] == {"n": 2, "m": 7, "note": {"by": "kim"}}


@pytest.mark.parametrize(
    ("assign", "error"),
    [
        ({"n": "${ 1 / 0 }"}, {"type": "expression-error", "payload": {"code": "PGX301"}}),
        # The members are evaluated in code-point order, not as they are written.
        (
            {"n": "${ 1 / 0 }", "m": "${ [1][3] }"},
            {"type": "expression-error", "payload": {"code": "PGX303"}},
        ),
        ({"grams": 11}, {"type": "state-invalid"}),
    ],
)
def test_a_set_step_that_fails_leaves_the_state_i_set_2(
    assign: JsonObject, error: JsonObject
) -> None:
    run = noting(assign)
    assert run.start() == [
        SCHEDULED,
        command("fail-step", activation="note#1", attempt=1, error=error),
        command("fail-run", error=error),
    ]
    assert run.state().value == {"n": 1}


def test_a_set_step_sees_the_state_left_by_the_one_before_it_i_set_3() -> None:
    steps: JsonObject = {
        "first": {"kind": "set", "assign": {"n": "${ state.n * 2 }"}, "next": "second"},
        "second": {"kind": "set", "assign": {"n": "${ state.n + 5 }"}, "next": "weigh"},
        "weigh": {
            "kind": "skill",
            "uses": "weigh@^1",
            "with": {"n": "${ state.n }"},
            "next": "done",
        },
        "done": {"kind": "end", "output": {}},
    }
    members: JsonObject = {"state": STATE, "initialState": {"n": 3}}
    run = Run(process(steps, members), skill("weigh"), pins=[pin("weigh")])
    assert run.start()[-1]["input"] == {"n": 11}
    # A set step has no output, and no entry in "steps".
    folded = run.state()
    assert [folded.result(folded.root, name) for name in ("first", "second")] == [None, None]
