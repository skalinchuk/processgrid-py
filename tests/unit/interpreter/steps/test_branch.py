"""The ``branch`` step."""

import pytest
from tests.unit.interpreter.runs import Run, command, process

from processgrid.core._json import JsonObject, JsonValue

SCHEDULED = command("schedule-step", activation="pick#1", attempt=1, kind="branch")
DIVISION = "${ 1 / input.n == 1 }"


def picking(*conditions: str, n: int) -> list[JsonObject]:
    """Return the reaction to the start of a run that goes to the case of its index, or ``rest``."""
    cases: list[JsonValue] = [
        {"when": when, "next": f"case{index}"} for index, when in enumerate(conditions)
    ]
    steps: JsonObject = {"pick": {"kind": "branch", "cases": cases, "default": "rest"}}
    for name in (*(f"case{index}" for index in range(len(conditions))), "rest"):
        steps[name] = {"kind": "end", "output": name}
    integer: JsonObject = {
        "type": "object",
        "properties": {"n": {"type": "integer"}},
        "required": ["n"],
    }
    return Run(process(steps, input_type=integer), data={"n": n}).start()


@pytest.mark.parametrize(
    ("n", "target"),
    [
        (5, "case0"),
        # Two cases hold: the first is taken.
        (9, "case0"),
        (3, "case1"),
        (0, "rest"),
    ],
)
def test_a_branch_goes_to_the_first_case_that_holds_i_branch_1_i_branch_3(
    n: int, target: str
) -> None:
    assert picking("${ input.n > 4 }", "${ input.n > 2 }", n=n) == [
        SCHEDULED,
        command("complete-step", activation="pick#1", attempt=1, next=target),
        command("schedule-step", activation=f"{target}#1", attempt=1, kind="end"),
        command("complete-step", activation=f"{target}#1", attempt=1, output=target),
        command("complete-run", output=target),
    ]


def test_a_condition_that_cannot_be_evaluated_fails_the_scope_i_branch_2() -> None:
    error: JsonObject = {"type": "expression-error", "payload": {"code": "PGX301"}}
    # The later case holds, and is not looked at.
    assert picking("${ input.n > 4 }", DIVISION, "${ true }", n=0) == [
        SCHEDULED,
        command("fail-step", activation="pick#1", attempt=1, error=error),
        command("fail-run", error=error),
    ]


def test_the_conditions_after_the_first_that_holds_are_not_evaluated_i_branch_1() -> None:
    assert picking("${ input.n == 0 }", DIVISION, n=0)[1]["next"] == "case0"


def test_the_target_is_decided_once_i_branch_3() -> None:
    """The state changes after the decision, and the recorded target stays."""
    steps: JsonObject = {
        "pick": {
            "kind": "branch",
            "cases": [{"when": "${ state.n == 0 }", "next": "note"}],
            "default": "rest",
        },
        "note": {"kind": "set", "assign": {"n": 1}, "next": "again"},
        "again": {
            "kind": "branch",
            "cases": [{"when": "${ state.n == 0 }", "next": "rest"}],
            "default": "done",
        },
        "rest": {"kind": "end", "output": "rest"},
        "done": {"kind": "end", "output": "done"},
    }
    state: JsonObject = {
        "type": "object",
        "properties": {"n": {"type": "integer"}},
        "required": ["n"],
    }
    run = Run(process(steps, {"state": state, "initialState": {"n": 0}}))
    found = run.start()
    targets = [each["next"] for each in found if "next" in each]
    assert targets == ["note", "done"]
    folded = run.state()
    assert [folded.result(folded.root, name) for name in ("pick", "note")] == [None, None]
