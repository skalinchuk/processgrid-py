"""The end of a scope instance, of a run, and its cancellation."""

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, graph, process, scripted

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.events import RunError, model_json
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.state import Activation, Scope

END: JsonObject = {"kind": "end", "output": {}}
HOLD: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "done"}
TEXT: JsonObject = {"type": "string"}


def ending(output: JsonValue) -> Run:
    steps: JsonObject = {"hold": HOLD, "done": {"kind": "end", "output": output}}
    return Run(process(steps, output_type=TEXT), kinds=KINDS)


def test_the_end_of_the_root_scope_instance_is_the_end_of_the_run_i_scope_1() -> None:
    run = ending("weighed")
    run.start()
    assert run.send("signal.received", name="go")[-1] == command("complete-run", output="weighed")
    assert run.send("run.cancel-requested") == []
    assert run.send("signal.received", name="go") == []


def test_an_output_that_is_not_valid_fails_the_run_i_scope_1() -> None:
    run = ending(7)
    run.start()
    found = run.send("signal.received", name="go")
    assert found[-1] == command("fail-run", error={"type": "output-invalid"})
    assert [each["type"] for each in found].count("complete-run") == 0


def test_the_end_of_an_item_or_a_branch_is_told_to_its_step_i_scope_1_i_scope_2() -> None:
    told: list[tuple[str, str, object]] = []

    def completed(reaction: Reaction, activation: Activation, scope: Scope) -> None:
        del reaction
        told.append((activation.id, scope.id, scope.output))

    def failed(reaction: Reaction, activation: Activation, scope: Scope, error: RunError) -> None:
        del reaction
        told.append((activation.id, scope.id, model_json(error)))

    def unused(_reaction: Reaction, _entry: Entry) -> None:
        raise AssertionError

    fails: JsonObject = {"kind": "end", "fail": {"error": "lab/spilt"}}
    branches: JsonObject = {
        "a": graph({"holdA": {**HOLD, "next": "doneA"}, "doneA": {"kind": "end", "output": 1}}),
        "b": graph({"holdB": {**HOLD, "next": "doneB"}, "doneB": fails}),
    }
    both: JsonObject = {"kind": "parallel", "branches": branches, "next": "done"}
    run = Run(process({"both": both, "done": END}), kinds=KINDS)
    run.start()
    run.kinds = KINDS.replacing(
        scripted("parallel", unused, scope_completed=completed, scope_failed=failed)
    )
    for _ in range(2):
        run.send("signal.received", name="go")
    assert told == [("both#1", "both#1.a", 1), ("both#1", "both#1.b", {"type": "lab/spilt"})]


def test_the_end_of_a_branch_is_not_told_to_a_step_that_ended_i_parallel_2() -> None:
    late: JsonObject = {"kind": "end", "fail": {"error": "lab/late"}}
    for last in (END, late):
        spill: JsonObject = {"kind": "end", "fail": {"error": "lab/spilt"}}
        branches: JsonObject = {"a": graph({"spill": spill}), "b": graph({"last": last})}
        both: JsonObject = {"kind": "parallel", "branches": branches, "next": "done"}
        found = Run(process({"both": both, "done": END}), kinds=KINDS).start()
        assert [each["type"] for each in found[-2:]] == ["fail-step", "fail-run"]
        assert [each["error"] for each in found[-2:]] == [{"type": "lab/spilt"}] * 2


@pytest.mark.parametrize("members", [{"reason": "Withdrawn."}, {}])
def test_a_request_cancels_the_run_with_all_it_holds_i_cancel_2(members: JsonObject) -> None:
    run = ending("weighed")
    run.start()
    assert run.send("run.cancel-requested", **members) == [
        command("cancel-step", activation="hold#1", reason="run-cancelled"),
        command("cancel-run", **members),
    ]
    assert run.send("run.cancel-requested") == []


@pytest.mark.parametrize(
    ("output", "sent", "last"),
    [
        ("weighed", "signal.received", "complete-run"),
        (7, "signal.received", "fail-run"),
        ("weighed", "run.cancel-requested", "cancel-run"),
    ],
)
def test_a_run_ends_with_one_final_command_and_nothing_follows_i_final_1(
    output: JsonValue, sent: str, last: str
) -> None:
    run = ending(output)
    commands = run.start()
    commands += run.send(sent, **({"name": "go"} if sent == "signal.received" else {}))
    finals = [c["type"] for c in commands if str(c["type"]).endswith("-run")]
    assert finals == [last]
    assert commands[-1]["type"] == last
    assert run.send("signal.received", name="go") == []
    assert run.send("run.cancel-requested") == []


def test_a_run_goes_on_from_its_history_alone_i_suspend_1_i_suspend_2() -> None:
    run = ending("weighed")
    run.start()
    resumed = ending("weighed")
    resumed.history = [dict(event) for event in run.history]
    assert resumed.send("signal.received", name="go") == run.send("signal.received", name="go")
