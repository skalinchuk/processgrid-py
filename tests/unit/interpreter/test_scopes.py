"""Items and branches that end, or are cancelled, while events wait in the queue of one reaction.

The kinds join as the chapters of map and parallel steps say, with the counts of their joins.
"""

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, graph, pin, process, scripted, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Kinds, Unbuilt, command_json
from processgrid.core.interpreter.commands import (
    complete_step,
    fail_step,
    join_map,
    join_parallel,
    start_map,
    start_parallel,
)
from processgrid.core.interpreter.entry import begin, enter
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import EventSignalReceived, RunError
from processgrid.core.interpreter.identifiers import branch_scope, item_scope
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.state import Activation, Scope, Status
from processgrid.core.interpreter.suspension import cancel_within
from processgrid.core.validator.values import member

END: JsonObject = {"kind": "end", "output": 1}
HOLD: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "over"}
NOTE: JsonObject = {"kind": "set", "assign": {"n": 1}, "next": "over"}
STATE: JsonObject = {
    "state": {"type": "object", "properties": {"n": {"type": "integer"}}},
    "initialState": {"n": 0},
}


def spill(error: str) -> JsonObject:
    return {"kind": "end", "fail": {"error": error}}


# --- the kinds -----------------------------------------------------------------------------------


def fork(reaction: Reaction, entry: Entry) -> None:
    branches = member(entry.step.value, "branches")
    begin(reaction, entry)
    reaction.emit(start_parallel(entry.activation, sorted(branches)))
    for name in sorted(branches):
        scope = reaction.state.scope(branch_scope(entry.activation, name))
        enter(reaction, str(member(branches, name)["start"]), scope)


def ended(activation: Activation, status: Status) -> list[str]:
    return sorted(str(each.branch) for each in activation.scopes if each.status == status)


def join(reaction: Reaction, activation: Activation) -> None:
    done, failed = ended(activation, "completed"), ended(activation, "failed")
    reaction.emit(
        join_parallel(
            activation.id,
            "first" if activation.step.value.get("join") == "first" else "all",
            completed=done,
            failed=failed,
            cancelled=[b for b in sorted(activation.branches) if b not in done + failed],
        )
    )


def branch_completed(reaction: Reaction, activation: Activation, scope: Scope) -> None:
    assert activation.active
    assert scope.status == "completed"
    if activation.step.value.get("join") == "first":
        cancel_within(reaction, activation, "join")
        join(reaction, activation)
        reaction.emit(complete_step(activation.id, output=scope.branch))
    elif len(ended(activation, "completed")) == len(activation.branches):
        join(reaction, activation)
        reaction.emit(complete_step(activation.id, output="all"))


def branch_failed(
    reaction: Reaction, activation: Activation, scope: Scope, error: RunError
) -> None:
    assert activation.active
    assert scope.status == "failed"
    if activation.step.value.get("join") != "first":
        cancel_within(reaction, activation, "join")
    elif len(ended(activation, "failed")) < len(activation.branches):
        return
    join(reaction, activation)
    reaction.emit(fail_step(activation.id, error))


def spread(reaction: Reaction, entry: Entry) -> None:
    items = entry.step.value["items"]
    assert isinstance(items, list)
    begin(reaction, entry)
    reaction.emit(start_map(entry.activation, items))
    for index in range(len(items)):
        scope = reaction.state.scope(item_scope(entry.activation, index))
        enter(reaction, str(member(entry.step.value, "body")["start"]), scope)


def gather(reaction: Reaction, activation: Activation) -> bool:
    """Join the items that ended when none is left to wait for, or one failed."""
    statuses = [each.status for each in activation.scopes]
    done, failed = statuses.count("completed"), statuses.count("failed")
    others = len(activation.items) - done - failed
    if others and not failed:
        return False
    reaction.emit(join_map(activation.id, completed=done, failed=failed, cancelled=others))
    return True


def item_completed(reaction: Reaction, activation: Activation, scope: Scope) -> None:
    del scope
    if gather(reaction, activation):
        reaction.emit(complete_step(activation.id, output=[]))


def item_failed(reaction: Reaction, activation: Activation, scope: Scope, error: RunError) -> None:
    del scope
    cancel_within(reaction, activation, "join")
    assert gather(reaction, activation)
    reaction.emit(fail_step(activation.id, error))


JOINING: Kinds = KINDS.replacing(
    scripted("parallel", fork, scope_completed=branch_completed, scope_failed=branch_failed),
    scripted("map", spread, scope_completed=item_completed, scope_failed=item_failed),
)


# --- the runs ------------------------------------------------------------------------------------


def fan(join: str | None = None, /, **branches: JsonObject) -> JsonObject:
    """Return a parallel step; a branch is its steps, the first of which is its start."""
    written: JsonObject = {name: graph(steps) for name, steps in branches.items()}
    chosen: JsonObject = {} if join is None else {"join": join}
    return {"kind": "parallel", "branches": written, **chosen, "next": "done"}


def running(step: JsonObject, members: JsonObject | None = None, kinds: Kinds = JOINING) -> Run:
    steps: JsonObject = {"both": step, "done": END}
    return Run(process(steps, members), skill("weigh"), pins=[pin("weigh")], kinds=kinds)


def brief(commands: list[JsonObject]) -> list[str]:
    """Return what the commands do to which activation, in brief."""
    return [
        " ".join(str(each[name]) for name in ("type", "activation", "timer") if name in each)
        for each in commands
    ]


def joined(activation: str, how: str, /, **lists: list[JsonValue]) -> JsonObject:
    none: JsonObject = {"completed": [], "failed": [], "cancelled": []}
    return command("join-parallel", activation=activation, join=how, **{**none, **lists})


def statuses(run: Run) -> dict[str, str]:
    return {name: each.status for name, each in run.state().scopes.items() if name}


# --- two ends in one entry -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("how", "a", "b", "at", "join", "output", "ends"),
    [
        ("all", END, END, "b", {"completed": ["a", "b"]}, "all", ("completed", "completed")),
        (
            "first",
            END,
            END,
            "a",
            {"completed": ["a"], "cancelled": ["b"]},
            "a",
            ("completed", "cancelled"),
        ),
        (
            "all",
            spill("lab/a"),
            spill("lab/b"),
            "a",
            {"failed": ["a"], "cancelled": ["b"]},
            {"type": "lab/a"},
            ("failed", "cancelled"),
        ),
        (
            "first",
            spill("lab/a"),
            spill("lab/b"),
            "b",
            {"failed": ["a", "b"]},
            {"type": "lab/b"},
            ("failed", "failed"),
        ),
        (
            "all",
            END,
            spill("lab/b"),
            "b",
            {"completed": ["a"], "failed": ["b"]},
            {"type": "lab/b"},
            ("completed", "failed"),
        ),
    ],
)
def test_branches_that_end_in_one_entry_join_as_their_ends_are_reacted_to(  # noqa: PLR0917 - one parameter for each column
    how: str,
    a: JsonObject,
    b: JsonObject,
    at: str,
    join: dict[str, list[JsonValue]],
    output: JsonValue,
    ends: tuple[str, str],
) -> None:
    run = running(fan(how, a={"doneA": a}, b={"doneB": b}))
    found = run.decide()
    assert not isinstance(found, Unbuilt)
    sequences = {
        str(command_json(each).get("activation")): number
        for number, each in enumerate(found, 2)
        if each.type in ("complete-step", "fail-step")
    }
    commands = run.start()
    assert brief(commands[2:6]) == [
        "schedule-step both#1.a/doneA#1",
        f"{'fail' if 'fail' in a else 'complete'}-step both#1.a/doneA#1",
        "schedule-step both#1.b/doneB#1",
        f"{'fail' if 'fail' in b else 'complete'}-step both#1.b/doneB#1",
    ]
    assert commands[6] == joined("both#1", how, **join)
    last = commands[7]
    assert (last["type"], last["activation"]) in {
        ("complete-step", "both#1"),
        ("fail-step", "both#1"),
    }
    assert last.get("output", last.get("error")) == output
    # The join is in the reaction to the end that decides it.
    assert command_json(found[6])["cause"] == sequences[f"both#1.{at}/done{at.upper()}#1"]
    assert [c for c in brief(commands[8:]) if "both#1" in c] == []
    assert statuses(run) == dict(zip(("both#1.a", "both#1.b"), ends, strict=True))


@pytest.mark.parametrize(
    ("last", "counts", "kind"),
    [
        (END, {"completed": 3, "failed": 0, "cancelled": 0}, "complete-step"),
        (spill("lab/spilt"), {"completed": 0, "failed": 1, "cancelled": 2}, "fail-step"),
    ],
)
def test_items_that_end_in_one_entry_join_as_their_ends_are_reacted_to(
    last: JsonObject, counts: JsonObject, kind: str
) -> None:
    body = graph({"last": last})
    run = running({"kind": "map", "items": [5, 6, 7], "body": body, "next": "done"})
    found = run.start()
    assert found[8] == command("join-map", activation="both#1", **counts)
    assert brief(found[9:10]) == [f"{kind} both#1"]
    assert sum(each["type"] == "join-map" for each in found) == 1


# --- what is queued in a cancelled scope instance ------------------------------------------------


def test_a_completion_queued_in_a_cancelled_branch_enters_nothing_i_route_1() -> None:
    branches: dict[str, JsonObject] = {
        "a": {"spill": spill("lab/spilt")},
        "b": {"note": NOTE, "over": END},
    }
    run = running(fan(**branches))
    assert brief(run.start())[2:] == [
        "schedule-step both#1.a/spill#1",
        "fail-step both#1.a/spill#1",
        "schedule-step both#1.b/note#1",
        "complete-step both#1.b/note#1",
        "join-parallel both#1",
        "fail-step both#1",
        "fail-run",
    ]
    assert statuses(run) == {"both#1.a": "failed", "both#1.b": "cancelled"}


def test_a_queued_end_in_a_cancelled_branch_cancels_the_timers_that_run() -> None:
    """The steps of both branches end in one reaction, the one of ``a`` first, by a failure."""

    def failing(reaction: Reaction, event: EventSignalReceived) -> None:
        del event
        first, *_ = reaction.state.active("wait")
        reaction.emit(fail_step(first.id, core_error("unavailable")))
        for other in reaction.state.active("skill"):
            if other.step.id == "weigh":
                reaction.emit(complete_step(other.id, output={}))
            else:
                reaction.emit(fail_step(other.id, core_error("unavailable")))

    kinds = JOINING.replacing(scripted("wait", begin, signal_received=failing))
    weigh: JsonObject = {"kind": "skill", "uses": "weigh@^1", "timeout": "1m", "next": "over"}
    retry: JsonObject = {"retry": {"maxAttempts": 3}}
    cases: list[tuple[str, JsonObject, list[str]]] = [
        ("weigh", {}, ["cancel-timer both#1.b/weigh#1/timeout"]),
        ("measure", {"onError": "over"}, ["cancel-timer both#1.b/measure#1/timeout"]),
        ("measure", {}, ["cancel-timer both#1.b/measure#1/timeout"]),
        # A step that waits for another attempt is active, and cancelled with the branch.
        ("measure", retry, []),
    ]
    for name, policy, expected in cases:
        step: JsonObject = {**weigh, **policy}
        run = running(fan(a={"hold": HOLD, "over": END}, b={name: step, "end": END}), kinds=kinds)
        run.start()
        found = brief(run.send("signal.received", name="go"))
        cancelled = [f"cancel-timer both#1.b/{name}#1/timeout", f"cancel-step both#1.b/{name}#1"]
        ending = "complete" if name == "weigh" else "fail"
        assert found == [
            "fail-step both#1.a/hold#1",
            f"{ending}-step both#1.b/{name}#1",
            *([] if expected else cancelled),
            "join-parallel both#1",
            "fail-step both#1",
            *expected,
            "fail-run",
        ]


def test_a_state_set_in_a_cancelled_branch_is_seen_by_a_wait_elsewhere_i_wait_8() -> None:
    inner = fan(a={"spill": spill("lab/spilt")}, b={"note": NOTE, "over": END})
    outer = fan(
        x={"hold": HOLD, "over": END},
        y={"inner": {**inner, "onError": "rest", "next": "rest"}, "rest": {**HOLD, "next": "end"}},
    )
    run = running(outer, STATE)
    found = brief(run.start())
    assert found[found.index("fail-step both#1.y/inner#1") + 1 :] == [
        # The reaction to the completion of the note, which is not routed.
        "complete-step both#1.x/hold#1",
        "schedule-step both#1.y/rest#1",
        "schedule-step both#1.x/over#1",
        "complete-step both#1.x/over#1",
    ]
    assert run.state().value == {"n": 1}


# --- nested fan-outs -----------------------------------------------------------------------------


def test_a_cancelled_fan_out_cancels_its_own_branches_that_run() -> None:
    inner = fan(c={"noteC": NOTE, "over": END}, d={"noteD": NOTE, "over": END})
    run = running(fan(p={"spill": spill("lab/spilt")}, q={"inner": inner, "done": END}))
    found = brief(run.start())
    assert found[found.index("complete-step both#1.q/inner#1.d/noteD#1") + 1 :] == [
        "cancel-step both#1.q/inner#1",
        "join-parallel both#1",
        "fail-step both#1",
        "fail-run",
    ]
    assert statuses(run) == {
        "both#1.p": "failed",
        "both#1.q": "cancelled",
        "both#1.q/inner#1.c": "cancelled",
        "both#1.q/inner#1.d": "cancelled",
    }


def test_a_fan_out_that_ended_in_a_cancelled_branch_is_not_routed() -> None:
    """The inner step completes before the failure of ``p`` is reacted to, and its end after it."""
    body = graph({"last": END})
    inner: JsonObject = {"kind": "map", "items": [5], "body": body, "next": "rest"}
    outer = fan(
        p={"note": {**NOTE, "next": "spill"}, "spill": spill("lab/spilt")},
        q={"inner": inner, "rest": END},
    )
    run = running(outer)
    found = brief(run.start())
    assert found[found.index("complete-step both#1.q/inner#1[0]/last#1") + 1 :] == [
        "schedule-step both#1.p/spill#1",
        "fail-step both#1.p/spill#1",
        "join-map both#1.q/inner#1",
        "complete-step both#1.q/inner#1",
        "join-parallel both#1",
        "fail-step both#1",
        "fail-run",
    ]
    assert statuses(run) == {
        "both#1.p": "failed",
        "both#1.q": "cancelled",
        "both#1.q/inner#1[0]": "completed",
    }


def test_the_join_of_an_inner_fan_out_completes_the_branch_around_it() -> None:
    inner = fan("first", c={"lastC": END}, d={"lastD": END})
    run = running(fan(p={"last": END}, q={"inner": {**inner, "next": "rest"}, "rest": END}))
    found = run.start()
    joins = [each for each in found if each["type"] == "join-parallel"]
    assert joins == [
        joined("both#1.q/inner#1", "first", completed=["c"], cancelled=["d"]),
        joined("both#1", "all", completed=["p", "q"]),
    ]
    assert brief(found)[-1] == "complete-run"
