"""Where a run goes when a step completes or fails."""

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, graph, pin, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Unbuilt

END: JsonObject = {"kind": "end", "output": {}}
HOLD: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}}
COUNT: JsonObject = {"type": "object", "properties": {"n": {"type": "integer"}}}
ERROR: JsonObject = {"type": "lab/spilt", "message": "Spilt.", "payload": {"ml": 3}}


def steps_of(commands: list[JsonObject]) -> list[str]:
    """Return what the commands do to which activation, in brief."""
    return [
        " ".join(str(each[name]) for name in ("type", "activation", "timer") if name in each)
        for each in commands
    ]


def calling(steps: JsonObject, members: JsonObject | None = None) -> Run:
    called = skill("weigh", output_type={"type": "integer"})
    return Run(process(steps, members), called, pins=[pin("weigh")], kinds=KINDS)


def weigh(**policy: JsonValue) -> JsonObject:
    return {"kind": "skill", "uses": "weigh@^1", "next": "done", **policy}


# --- completion ----------------------------------------------------------------------------------


def test_a_completion_enters_the_next_step_i_route_1() -> None:
    run = calling({"weigh": weigh(next="hold"), "hold": {**HOLD, "next": "done"}, "done": END})
    run.start()
    found = run.send("step.completed", activation="weigh#1", attempt=1, output=0)
    assert steps_of(found) == ["schedule-step hold#1"]


def test_a_completion_cancels_the_running_timers_first_i_route_1() -> None:
    run = calling({"weigh": weigh(timeout="1m"), "done": END})
    run.start()
    found = run.send("step.completed", activation="weigh#1", attempt=1, output=0)
    assert steps_of(found) == [
        "cancel-timer weigh#1/timeout",
        "schedule-step done#1",
        "complete-step done#1",
        "complete-run",
    ]


def test_a_completion_with_a_target_enters_it_i_route_1() -> None:
    pick: JsonObject = {"kind": "branch", "cases": [], "default": "other"}
    run = calling({"pick": pick, "hold": {**HOLD, "next": "done"}, "other": END, "done": END})
    assert steps_of(run.start()) == [
        "schedule-step pick#1",
        "complete-step pick#1",
        "schedule-step other#1",
        "complete-step other#1",
        "complete-run",
    ]


def test_a_loop_makes_another_visit_i_route_1_e_id_4() -> None:
    run = calling({"weigh": weigh(next="weigh"), "done": END})
    run.start()
    for visit in (1, 2):
        found = run.send("step.completed", activation=f"weigh#{visit}", attempt=1, output=0)
        assert steps_of(found) == [f"schedule-step weigh#{visit + 1}"]


def test_a_completion_in_an_item_stays_in_its_scope_instance_i_route_1() -> None:
    body = graph({"weigh": weigh(next="hold"), "hold": {**HOLD, "next": "done"}, "done": END})
    each: JsonObject = {"kind": "map", "items": "${ [0, 1] }", "body": body, "next": "out"}
    run = calling({"each": each, "out": END})
    assert steps_of(run.start()) == [
        "schedule-step each#1",
        "start-map each#1",
        "schedule-step each#1[0]/weigh#1",
        "schedule-step each#1[1]/weigh#1",
    ]
    found = run.send("step.completed", activation="each#1[1]/weigh#1", attempt=1, output=0)
    assert steps_of(found) == ["schedule-step each#1[1]/hold#1"]


def beside_a_wait(assign: JsonObject, members: JsonObject | None) -> Run:
    """Return a run with a step that weighs, then assigns, beside a step that waits."""
    branches: JsonObject = {
        "a": graph(
            {
                "weigh": weigh(next="note"),
                "note": {"kind": "set", "assign": assign, "next": "seen"},
                "seen": weigh(next="over"),
                "over": END,
            }
        ),
        "b": graph({"hold": {**HOLD, "next": "gone"}, "gone": END}),
    }
    run = calling(
        {"both": {"kind": "parallel", "branches": branches, "next": "done"}, "done": END}, members
    )
    run.start()
    return run


def test_a_new_state_is_shown_to_the_waits_after_the_routing_i_wait_8() -> None:
    run = beside_a_wait({"n": 1}, {"state": COUNT, "initialState": {"n": 0}})
    found = run.send("step.completed", activation="both#1.a/weigh#1", attempt=1, output=0)
    assert steps_of(found) == [
        "schedule-step both#1.a/note#1",
        "complete-step both#1.a/note#1",
        "schedule-step both#1.a/seen#1",
        "complete-step both#1.b/hold#1",
        "schedule-step both#1.b/gone#1",
        "complete-step both#1.b/gone#1",
    ]


def test_a_completion_without_a_state_wakes_no_wait_i_wait_8() -> None:
    run = beside_a_wait({"n": 1}, None)
    found = run.send("step.completed", activation="both#1.a/weigh#1", attempt=1, output=0)
    assert steps_of(found) == [
        "schedule-step both#1.a/note#1",
        "complete-step both#1.a/note#1",
        "schedule-step both#1.a/seen#1",
    ]


# --- failure -------------------------------------------------------------------------------------


def failing(
    on_error: JsonValue = None, error: JsonObject = ERROR, **policy: JsonValue
) -> list[JsonObject]:
    """Return the reaction to the failure of a step with this ``onError``."""
    handled: JsonObject = {} if on_error is None else {"onError": on_error}
    report: JsonObject = {"kind": "end", "output": {"was": "${ steps.weigh.error.type }"}}
    run = calling({"weigh": weigh(**handled, **policy), "report": report, "done": END})
    run.start()
    return run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)


def test_a_failure_enters_the_step_that_handles_it_i_error_1_i_error_2() -> None:
    found = failing("report")
    assert steps_of(found) == ["schedule-step report#1", "complete-step report#1", "complete-run"]
    assert found[-1]["output"] == {"was": "lab/spilt"}


@pytest.mark.parametrize("on_error", ["report", {"error": "lab/broken"}, None])
def test_a_final_failure_cancels_the_running_timers_first_i_error_1(on_error: JsonValue) -> None:
    found = steps_of(failing(on_error, timeout="1m"))
    assert found[0] == "cancel-timer weigh#1/timeout"
    assert not any(each.startswith("cancel-timer") for each in found[1:])


def test_a_failure_that_nothing_handles_fails_the_scope_instance_unchanged_i_error_1() -> None:
    assert failing() == [command("fail-run", error=ERROR)]


def test_a_typed_failure_fails_the_scope_instance_i_error_1() -> None:
    failure: JsonObject = {
        "error": "lab/broken",
        "message": "Was ${ steps.weigh.error.type }",
        "payload": {"of": "${ steps.weigh.error.message }"},
    }
    error: JsonObject = {
        "type": "lab/broken",
        "message": "Was lab/spilt",
        "payload": {"of": "Spilt."},
    }
    assert failing(failure) == [command("fail-run", error=error)]
    assert failing({"error": "lab/broken"}) == [command("fail-run", error={"type": "lab/broken"})]


def test_a_typed_failure_that_cannot_be_evaluated_is_an_expression_error_i_error_1() -> None:
    failure: JsonObject = {"error": "lab/broken", "message": "Was ${ 1 / 0 }"}
    error: JsonObject = {"type": "expression-error", "payload": {"code": "PGX301"}}
    assert failing(failure) == [command("fail-run", error=error)]


def test_a_failed_step_is_read_as_its_latest_outcome_i_error_2() -> None:
    report: JsonObject = {"kind": "wait", **HOLD, "next": "weigh"}
    done: JsonObject = {"kind": "end", "output": "${ steps.weigh.output }"}
    run = calling({"weigh": weigh(onError="report"), "report": report, "done": done})
    run.start()
    run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    assert steps_of(run.send("signal.received", name="go")) == [
        "complete-step report#1",
        "schedule-step weigh#2",
    ]
    found = run.send("step.completed", activation="weigh#2", attempt=1, output=5)
    assert found[-1] == command("complete-run", output=5)


# --- the end of an end step ----------------------------------------------------------------------


def test_the_end_of_an_end_step_is_the_end_of_its_scope_instance_i_end_3_i_end_4() -> None:
    assert steps_of(calling({"done": END}).start()) == [
        "schedule-step done#1",
        "complete-step done#1",
        "complete-run",
    ]
    failed = calling({"done": {"kind": "end", "fail": {"error": "lab/spilt"}}}).start()
    assert steps_of(failed) == ["schedule-step done#1", "fail-step done#1", "fail-run"]
    assert failed[-1]["error"] == {"type": "lab/spilt"}


# --- the kinds of the engine ---------------------------------------------------------------------


def test_the_rules_need_only_the_kinds_they_ask() -> None:
    run = calling({"weigh": weigh(next="hold"), "hold": {**HOLD, "next": "done"}, "done": END})
    run.start()
    run.kinds = None
    run.record("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    found = run.decide()
    assert not isinstance(found, Unbuilt)
    assert [each.type for each in found] == ["fail-run"]


# --- readings of the specification ---------------------------------------------------------------


def both(a: JsonObject, b: JsonObject, **policy: JsonValue) -> list[JsonObject]:
    """Return the start of a run with two branches, which a failed branch ends."""
    branches: JsonObject = {"a": graph(a), "b": graph(b)}
    step: JsonObject = {"kind": "parallel", "branches": branches, "next": "done", **policy}
    return calling({"both": step, "done": END}).start()


def test_a_join_reads_every_branch_that_ended_in_the_same_reaction_i_react_3() -> None:
    """Both branches end before the end of the first is reacted to: the first joins the step."""
    found = both({"first": END}, {"second": END})
    assert steps_of(found)[2:] == [
        "schedule-step both#1.a/first#1",
        "complete-step both#1.a/first#1",
        "schedule-step both#1.b/second#1",
        "complete-step both#1.b/second#1",
        "complete-step both#1",
        "schedule-step done#1",
        "complete-step done#1",
        "complete-run",
    ]


def test_a_completion_is_routed_in_a_branch_whose_step_has_ended_i_route_1() -> None:
    """The branch ``b`` has no active step when ``a`` fails, so nothing in it is cancelled.

    ``I-ROUTE-1`` has no condition on the parallel step, and enters the next step of ``b``.
    """
    found = both(
        {"spill": {"kind": "end", "fail": {"error": "lab/spilt"}}},
        {
            "note": {"kind": "set", "assign": {}, "next": "hold"},
            "hold": {**HOLD, "next": "over"},
            "over": END,
        },
    )
    assert steps_of(found)[2:] == [
        "schedule-step both#1.a/spill#1",
        "fail-step both#1.a/spill#1",
        "schedule-step both#1.b/note#1",
        "complete-step both#1.b/note#1",
        "fail-step both#1",
        "schedule-step both#1.b/hold#1",
        "fail-run",
    ]
