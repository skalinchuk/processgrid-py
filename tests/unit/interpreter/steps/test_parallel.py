"""The rules of the ``parallel`` step."""

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, graph, process

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Kinds
from processgrid.core.interpreter.steps.parallel import Parallel
from processgrid.core.interpreter.steps.wait import Wait

BRANCHING: Kinds = KINDS.replacing(Wait(), Parallel())
STATE: JsonObject = {
    "state": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]},
    "initialState": {"n": 0},
}


def end(output: JsonValue) -> JsonObject:
    return {"kind": "end", "output": output}


def spill(error: str, **members: JsonValue) -> JsonObject:
    return {"kind": "end", "fail": {"error": error, **members}}


def hold(name: str, following: str, **members: JsonValue) -> JsonObject:
    """Return a wait for the signal ``name``."""
    return {
        "kind": "wait",
        "until": {"type": "signal", "signal": name},
        "next": following,
        **members,
    }


def fan(branches: JsonObject, **members: JsonValue) -> JsonObject:
    """Return a parallel step; a branch is the object of its steps, the first its start."""
    written: JsonObject = {}
    for name, steps in branches.items():
        assert isinstance(steps, dict)
        written[name] = graph(steps)
    return {"kind": "parallel", "branches": written, "next": "done", **members}


def running(step: JsonObject, members: JsonObject | None = None) -> Run:
    """Return a run of ``step``, whose ``onError`` may name ``rest``, a wait."""
    steps: JsonObject = {"both": step, "rest": hold("never", "done"), "done": end(1)}
    return Run(process(steps, members), kinds=BRANCHING)


def ending(name: str, last: JsonObject) -> JsonObject:
    """Return a branch that ends with ``last`` once the signal ``name`` came."""
    return {f"hold{name}": hold(name, f"last{name}"), f"last{name}": last}


def three(**members: JsonValue) -> Run:
    """Return a run whose branches ``a`` and ``b`` complete, and whose branch ``c`` fails."""
    branches: JsonObject = {
        "c": ending("c", spill("lab/c", payload=None)),
        "a": ending("a", end("A")),
        "b": ending("b", end(None)),
    }
    run = running(fan(branches, **members))
    run.start()
    return run


def brief(commands: list[JsonObject]) -> list[str]:
    """Return what the commands do to which activation, in brief."""
    return [
        " ".join(str(each[name]) for name in ("type", "activation", "timer") if name in each)
        for each in commands
    ]


def joined(how: str, activation: str = "both#1", /, **lists: list[JsonValue]) -> JsonObject:
    none: JsonObject = {"completed": [], "failed": [], "cancelled": []}
    return command("join-parallel", activation=activation, join=how, **{**none, **lists})


def completed(output: JsonValue, activation: str = "both#1") -> JsonObject:
    return command("complete-step", activation=activation, attempt=1, output=output)


def failed(error: JsonObject, activation: str = "both#1") -> JsonObject:
    return command("fail-step", activation=activation, attempt=1, error=error)


def cancelled(activation: str, reason: str) -> JsonObject:
    return command("cancel-step", activation=activation, reason=reason)


def from_join(commands: list[JsonObject], activation: str = "both#1") -> list[JsonObject]:
    """Return the join of ``activation`` and the command that follows it."""
    found = [
        at
        for at, each in enumerate(commands)
        if each["type"] == "join-parallel" and each["activation"] == activation
    ]
    assert len(found) == 1
    return commands[found[0] : found[0] + 2]


# --- entry ---------------------------------------------------------------------------------------


def test_the_branches_are_entered_in_the_order_of_their_names_i_parallel_1() -> None:
    names = ["b", "ab", "a10", "aB"]
    run = running(fan({name: ending(name, end(1)) for name in names}, timeout="1m"))
    assert run.start() == [
        command("schedule-step", activation="both#1", attempt=1, kind="parallel"),
        command("start-timer", timer="both#1/timeout", duration=60_000),
        command("start-parallel", activation="both#1", branches=["a10", "aB", "ab", "b"]),
        *[
            command(
                "schedule-step", activation=f"both#1.{name}/hold{name}#1", attempt=1, kind="wait"
            )
            for name in ["a10", "aB", "ab", "b"]
        ],
    ]


def test_the_timeout_starts_also_when_every_branch_ends_in_the_entry_i_enter_3() -> None:
    run = running(fan({"a": {"lasta": end(1)}, "b": {"lastb": end(2)}}, timeout="1m"))
    found = brief(run.start())
    assert found[1] == "start-timer both#1/timeout"
    at = found.index("complete-step both#1")
    assert found[at + 1 : at + 3] == ["cancel-timer both#1/timeout", "schedule-step done#1"]


# --- the join all --------------------------------------------------------------------------------


@pytest.mark.parametrize("members", [{}, {"join": "all"}])
def test_all_completes_with_the_output_of_every_branch_i_parallel_2(members: JsonObject) -> None:
    run = running(fan({"b": ending("b", end(None)), "a": ending("a", end("A"))}, **members))
    run.start()
    assert brief(run.send("signal.received", name="b")) == [
        "complete-step both#1.b/holdb#1",
        "schedule-step both#1.b/lastb#1",
        "complete-step both#1.b/lastb#1",
    ]
    found = run.send("signal.received", name="a")
    assert found[3:5] == [joined("all", completed=["a", "b"]), completed({"a": "A", "b": None})]
    assert found[-1] == command("complete-run", output=1)


@pytest.mark.parametrize("members", [{}, {"join": "all"}])
def test_all_fails_with_the_first_branch_to_fail_i_parallel_3(members: JsonObject) -> None:
    run = three(onError="rest", **members)
    run.send("signal.received", name="a")
    assert run.send("signal.received", name="c")[3:] == [
        cancelled("both#1.b/holdb#1", "join"),
        joined("all", completed=["a"], failed=["c"], cancelled=["b"]),
        failed({"type": "lab/c", "payload": None}),
        command("schedule-step", activation="rest#1", attempt=1, kind="wait"),
    ]


# --- the join first ------------------------------------------------------------------------------


def test_first_completes_with_the_first_branch_to_complete_i_parallel_2() -> None:
    run = three(join="first")
    assert brief(run.send("signal.received", name="c"))[-1] == "fail-step both#1.c/lastc#1"
    found = run.send("signal.received", name="b")
    assert found[3:6] == [
        cancelled("both#1.a/holda#1", "join"),
        joined("first", completed=["b"], failed=["c"], cancelled=["a"]),
        completed({"branch": "b", "output": None}),
    ]


def test_first_fails_with_the_last_branch_to_fail_i_parallel_3() -> None:
    names = ["a", "b", "c"]
    branches: JsonObject = {name: ending(name, spill(f"lab/{name}")) for name in names}
    run = running(fan(branches, join="first"))
    run.start()
    for name in ("c", "a"):
        assert len(run.send("signal.received", name=name)) == 3
    assert run.send("signal.received", name="b")[3:] == [
        joined("first", failed=["a", "b", "c"]),
        failed({"type": "lab/b"}),
        command("fail-run", error={"type": "lab/b"}),
    ]


# --- ends in one reaction ------------------------------------------------------------------------


A, B, X, Y = end("A"), end("B"), spill("lab/x"), spill("lab/y")


@pytest.mark.parametrize(
    ("how", "lasts", "expected"),
    [
        ("all", (A, B), [joined("all", completed=["a", "b"]), completed({"a": "A", "b": "B"})]),
        (
            "first",
            (A, B),
            [
                joined("first", completed=["a"], cancelled=["b"]),
                completed({"branch": "a", "output": "A"}),
            ],
        ),
        ("all", (X, Y), [joined("all", failed=["a"], cancelled=["b"]), failed({"type": "lab/x"})]),
        ("first", (X, Y), [joined("first", failed=["a", "b"]), failed({"type": "lab/y"})]),
        (
            "all",
            (A, Y),
            [joined("all", completed=["a"], failed=["b"]), failed({"type": "lab/y"})],
        ),
        (
            "all",
            (X, B),
            [joined("all", failed=["a"], cancelled=["b"]), failed({"type": "lab/x"})],
        ),
        (
            "first",
            (X, B),
            [
                joined("first", completed=["b"], failed=["a"]),
                completed({"branch": "b", "output": "B"}),
            ],
        ),
    ],
)
def test_branches_that_end_in_one_reaction_end_in_the_order_of_the_events_i_parallel_4(
    how: str, lasts: tuple[JsonObject, JsonObject], expected: list[JsonObject]
) -> None:
    branches: JsonObject = {"b": {"lastb": lasts[1]}, "a": {"lasta": lasts[0]}}
    found = running(fan(branches, join=how)).start()
    assert from_join(found) == expected
    # An end that was still in the queue leads to nothing.
    assert sum(each["type"] == "join-parallel" for each in found) == 1


def test_a_branch_whose_end_is_queued_at_the_join_is_cancelled_without_a_command() -> None:
    """The state completes two waits, and the branch of the first fails before the other ends."""
    until: JsonObject = {"type": "condition", "condition": "${ state.n > 0 }"}

    def waiting(last: str) -> JsonObject:
        return {"kind": "wait", "until": until, "next": last, "timeout": "1m"}

    branches: JsonObject = {
        "a": {"watcha": waiting("lasta"), "lasta": spill("lab/a")},
        "b": {"watchb": waiting("noteb"), "noteb": hold("never", "lastb"), "lastb": end(1)},
        "c": {
            "holdc": hold("go", "note"),
            "note": {"kind": "set", "assign": {"n": 1}, "next": "restc"},
            "restc": hold("never", "lastc"),
            "lastc": end(1),
        },
    }
    run = running(fan(branches), STATE)
    run.start()
    found = run.send("signal.received", name="go")
    assert from_join(found) == [
        joined("all", failed=["a"], cancelled=["b", "c"]),
        failed({"type": "lab/a"}),
    ]
    reasons = [each["activation"] for each in found if each["type"] == "cancel-step"]
    assert reasons == ["both#1.c/restc#1", "both#1.b/noteb#1"]


# --- timeout and cancellation --------------------------------------------------------------------


@pytest.mark.parametrize("how", ["all", "first"])
def test_the_timeout_cancels_the_branches_that_run_i_parallel_5(how: str) -> None:
    ended = {"all": "a", "first": "c"}[how]
    run = three(join=how, timeout="1m", onError="rest")
    run.send("signal.received", name=ended)
    others = [name for name in ("a", "b", "c") if name != ended]
    lists: dict[str, list[JsonValue]] = {
        "completed" if how == "all" else "failed": [ended],
        "cancelled": [*others],
    }
    assert run.send("timer.fired", timer="both#1/timeout") == [
        *[cancelled(f"both#1.{name}/hold{name}#1", "timeout") for name in others],
        joined(how, **lists),
        failed({"type": "timeout"}),
        command("schedule-step", activation="rest#1", attempt=1, kind="wait"),
    ]
    # What comes for a cancelled branch finds no step that waits.
    assert run.send("signal.received", name=others[0]) == []


def test_the_activations_are_cancelled_in_the_order_of_their_scheduling_i_parallel_5() -> None:
    branches: JsonObject = {
        "a": {"starta": hold("go", "holda"), **ending("a", end(1))},
        "b": ending("b", end(1)),
    }
    run = running(fan(branches, timeout="1m"))
    run.start()
    run.send("signal.received", name="go")
    found = run.send("timer.fired", timer="both#1/timeout")
    assert found[:2] == [
        cancelled("both#1.b/holdb#1", "timeout"),
        cancelled("both#1.a/holda#1", "timeout"),
    ]


def test_a_cancelled_run_cancels_the_branches_before_their_step_i_cancel_1() -> None:
    run = three(timeout="1m")
    assert run.send("run.cancel-requested") == [
        *[cancelled(f"both#1.{name}/hold{name}#1", "run-cancelled") for name in "abc"],
        command("cancel-timer", timer="both#1/timeout"),
        cancelled("both#1", "run-cancelled"),
        command("cancel-run"),
    ]


# --- parallel steps in parallel steps, and what the branches share -------------------------------


def nested(**members: JsonValue) -> Run:
    inner = fan({"c": ending("c", spill("lab/c")), "d": ending("d", end("D"))}, **members)
    branches: JsonObject = {
        "p": ending("p", spill("lab/p")),
        "q": {"inner": {**inner, "next": "lastq"}, "lastq": end("${ steps.inner.output }")},
    }
    run = running(fan(branches))
    run.start()
    return run


def test_an_inner_join_goes_on_in_its_branch_i_parallel_2() -> None:
    run = nested(join="first")
    found = run.send("signal.received", name="d")
    assert from_join(found, "both#1.q/inner#1") == [
        joined("first", "both#1.q/inner#1", completed=["d"], cancelled=["c"]),
        completed({"branch": "d", "output": "D"}, "both#1.q/inner#1"),
    ]
    assert found[-1] == completed({"branch": "d", "output": "D"}, "both#1.q/lastq#1")


def test_the_failure_of_an_inner_branch_fails_both_steps_unchanged_i_parallel_3() -> None:
    found = nested().send("signal.received", name="c")
    assert found[3:] == [
        cancelled("both#1.q/inner#1.d/holdd#1", "join"),
        joined("all", "both#1.q/inner#1", failed=["c"], cancelled=["d"]),
        failed({"type": "lab/c"}, "both#1.q/inner#1"),
        cancelled("both#1.p/holdp#1", "join"),
        joined("all", failed=["q"], cancelled=["p"]),
        failed({"type": "lab/c"}),
        command("fail-run", error={"type": "lab/c"}),
    ]


def test_an_inner_step_is_cancelled_with_its_branches_i_cancel_1() -> None:
    found = nested().send("signal.received", name="p")
    assert found[3:7] == [
        cancelled("both#1.q/inner#1.c/holdc#1", "join"),
        cancelled("both#1.q/inner#1.d/holdd#1", "join"),
        cancelled("both#1.q/inner#1", "join"),
        joined("all", failed=["p"], cancelled=["q"]),
    ]


def test_a_step_that_is_entered_again_has_new_branches() -> None:
    both = fan({"a": ending("a", end(1)), "b": ending("b", spill("lab/b"))}, onError="again")
    steps: JsonObject = {"both": both, "again": hold("go", "both"), "done": end(1)}
    run = Run(process(steps), kinds=BRANCHING)
    run.start()
    run.send("signal.received", name="a")
    run.send("signal.received", name="b")
    entered = brief(run.send("signal.received", name="go"))
    assert entered[-2:] == ["schedule-step both#2.a/holda#1", "schedule-step both#2.b/holdb#1"]
    found = run.send("signal.received", name="b")
    assert from_join(found, "both#2")[0] == joined("all", "both#2", failed=["b"], cancelled=["a"])


def test_the_branches_share_the_state_of_the_run() -> None:
    branches: JsonObject = {
        "a": {
            "holda": hold("a", "note"),
            "note": {"kind": "set", "assign": {"n": 5}, "next": "lasta"},
            "lasta": end("${ state.n }"),
        },
        "b": ending("b", end("${ state.n }")),
    }
    run = running(fan(branches), STATE)
    run.start()
    run.send("signal.received", name="a")
    found = run.send("signal.received", name="b")
    assert from_join(found)[1] == completed({"a": 5, "b": 5})
