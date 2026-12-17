"""The ``map`` step."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.runs import Run, command, graph, pin, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Unbuilt, command_json

ERROR: JsonObject = {"type": "unavailable", "message": "No answer."}
TIMEOUT: JsonObject = {"type": "timeout"}
LIST: JsonObject = {
    "type": "object",
    "properties": {"list": {"type": "array", "items": {"type": "integer"}}},
    "required": ["list"],
}
WEIGH: JsonObject = {
    "kind": "skill",
    "uses": "weigh@^1",
    "with": {"n": "${ item }"},
    "next": "out",
}
WEIGHED: JsonObject = {"weigh": WEIGH, "out": {"kind": "end", "output": "${ steps.weigh.output }"}}
AT_ONCE: JsonObject = {"out": {"kind": "end", "output": "${ item * 10 }"}}
FAIL: JsonObject = {"kind": "end", "fail": {"error": "lab/spilt", "payload": "${ item }"}}


def mapping(
    count: int,
    body: JsonObject = WEIGHED,
    *,
    concurrency: JsonValue = "unbounded",
    members: JsonObject | None = None,
    policy: JsonObject | None = None,
    **step: JsonValue,
) -> Run:
    """Return a run of a ``map`` step, with ``policy`` and ``step``, over 0 to ``count`` - 1."""
    each: JsonObject = {
        "kind": "map",
        "items": "${ input.list }",
        "concurrency": concurrency,
        "body": graph(body),
        "next": "done",
        **(policy or {}),
        **step,
    }
    steps: JsonObject = {"each": each, "done": {"kind": "end", "output": "${ steps.each.output }"}}
    if "onError" in step:
        steps["caught"] = {"kind": "end", "output": "${ steps.each.error.type }"}
    return Run(
        process(steps, members, input_type=LIST),
        skill("weigh", output_type={"type": ["integer", "null"]}),
        pins=[pin("weigh")],
        data={"list": list(range(count))},
    )


def brief(commands: list[JsonObject]) -> list[str]:
    """Return what the commands do to which activation, in brief."""
    return [
        " ".join(str(each[name]) for name in ("type", "activation", "timer") if name in each)
        for each in commands
    ]


def entering(*indexes: int) -> list[str]:
    """Return the entries of the items ``indexes`` whose first step is ``weigh``, in brief."""
    return [f"schedule-step each#1[{index}]/weigh#1" for index in indexes]


def joining(completed: int, failed: int, cancelled: int, activation: str = "each#1") -> JsonObject:
    return command(
        "join-map", activation=activation, completed=completed, failed=failed, cancelled=cancelled
    )


def weighed(run: Run, index: int, output: JsonValue) -> list[JsonObject]:
    """Return the reaction to the result of the skill in the item ``index``."""
    activation = f"each#1[{index}]/weigh#1"
    return run.send("step.completed", activation=activation, attempt=1, output=output)


def ending(index: int) -> list[str]:
    """Return the entry of the end step of an item, in brief."""
    out = f"each#1[{index}]/out#1"
    return [f"schedule-step {out}", f"complete-step {out}"]


# --- the entry -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("concurrency", "recorded", "entered"),
    [
        (1, {"concurrency": 1}, 1),
        (2, {"concurrency": 2}, 2),
        (3, {"concurrency": 3}, 3),
        (4, {"concurrency": 4}, 3),
        ("unbounded", {}, 3),
        # A whole number, as the schema counts it.
        (Decimal("2.0"), {"concurrency": 2}, 2),
    ],
)
def test_the_entry_starts_as_many_items_as_may_run_i_map_1(
    concurrency: JsonValue, recorded: JsonObject, entered: int
) -> None:
    found = mapping(3, concurrency=concurrency, timeout="1m").start()
    assert found[:3] == [
        command("schedule-step", activation="each#1", attempt=1, kind="map"),
        command("start-timer", timer="each#1/timeout", duration=60_000),
        command("start-map", activation="each#1", items=[0, 1, 2], **recorded),
    ]
    assert all(type(each["concurrency"]) is int for each in found if "concurrency" in each)
    assert brief(found[3:]) == entering(*range(entered))
    assert [each["input"] for each in found[3:]] == [{"n": index} for index in range(entered)]


def test_a_step_without_a_timeout_starts_no_timer_i_map_1() -> None:
    assert brief(mapping(1).start()) == ["schedule-step each#1", "start-map each#1", *entering(0)]


def test_items_that_cannot_be_evaluated_fail_the_entry_i_map_1() -> None:
    error: JsonObject = {"type": "expression-error", "payload": {"code": "PGX303"}}
    assert mapping(1, items="${ [input.list][1] }", timeout="1m").start() == [
        command("schedule-step", activation="each#1", attempt=1, kind="map"),
        command("fail-step", activation="each#1", attempt=1, error=error),
        command("fail-run", error=error),
    ]


@pytest.mark.parametrize(("concurrency", "recorded"), [(2, {"concurrency": 2}), ("unbounded", {})])
def test_an_empty_list_completes_at_once_without_a_timer_i_map_1(
    concurrency: JsonValue, recorded: JsonObject
) -> None:
    assert mapping(0, concurrency=concurrency, timeout="1m").start() == [
        command("schedule-step", activation="each#1", attempt=1, kind="map"),
        command("start-map", activation="each#1", items=[], **recorded),
        joining(0, 0, 0),
        command("complete-step", activation="each#1", attempt=1, output=[]),
        command("schedule-step", activation="done#1", attempt=1, kind="end"),
        command("complete-step", activation="done#1", attempt=1, output=[]),
        command("complete-run", output=[]),
    ]


def test_the_body_reads_its_item_and_the_graphs_around_it_i_map_2() -> None:
    inner: JsonObject = {
        "kind": "map",
        "items": "${ [vial, vial + 1] }",
        "concurrency": "unbounded",
        "body": graph({"last": {"kind": "end", "output": "${ [vial, item, steps.weigh.output] }"}}),
        "next": "out",
    }
    weigh: JsonObject = {**WEIGH, "with": {"n": "${ vial }"}, "next": "inner"}
    out: JsonObject = {"kind": "end", "output": "${ steps.inner.output }"}
    run = mapping(2, {"weigh": weigh, "inner": inner, "out": out}, policy={"as": "vial"})
    assert [each["input"] for each in run.start()[2:]] == [{"n": 0}, {"n": 1}]
    weighed(run, 1, 71)
    assert weighed(run, 0, 70)[-1] == command(
        "complete-run", output=[[[0, 0, 70], [0, 1, 70]], [[1, 1, 71], [1, 2, 71]]]
    )


# --- completion ----------------------------------------------------------------------------------


def test_an_item_that_completes_starts_the_next_and_the_last_joins_i_map_3_i_map_5() -> None:
    run = mapping(4, concurrency=2, timeout="1m")
    run.start()
    assert brief(weighed(run, 1, 11)) == [*ending(1), *entering(2)]
    assert brief(weighed(run, 2, None)) == [*ending(2), *entering(3)]
    # Every item was started: nothing follows until the last one completes.
    assert brief(weighed(run, 3, 13)) == ending(3)
    found = weighed(run, 0, 10)
    assert brief(found)[:2] == ending(0)
    # The outputs are in the order of the indexes, and not of the ends.
    assert found[2:5] == [
        joining(4, 0, 0),
        command("complete-step", activation="each#1", attempt=1, output=[10, 11, None, 13]),
        command("cancel-timer", timer="each#1/timeout"),
    ]
    assert found[-1] == command("complete-run", output=[10, 11, None, 13])


def test_items_that_end_in_their_entry_complete_the_step_in_one_reaction_i_map_3() -> None:
    run = mapping(3, AT_ONCE, concurrency=2, timeout="1m")
    found = run.start()
    assert brief(found[3:]) == [
        *ending(0),
        *ending(1),
        *ending(2),
        "join-map each#1",
        "complete-step each#1",
        "cancel-timer each#1/timeout",
        "schedule-step done#1",
        "complete-step done#1",
        "complete-run",
    ]
    assert found[9:11] == [
        joining(3, 0, 0),
        command("complete-step", activation="each#1", attempt=1, output=[0, 10, 20]),
    ]


def test_the_next_item_starts_in_the_reaction_to_the_end_of_the_one_before_i_map_3() -> None:
    found = mapping(3, AT_ONCE, concurrency=1).decide()
    assert not isinstance(found, Unbuilt)
    commands = [command_json(each) for each in found]
    # The commands have the sequences from 2 on, and each names what it reacts to.
    ends = {each["activation"]: at for at, each in enumerate(commands[:-1], 2) if "output" in each}
    causes = {each.get("activation"): each["cause"] for each in commands}
    assert causes["each#1[0]/out#1"] == 1
    assert causes["each#1[1]/out#1"] == ends["each#1[0]/out#1"]
    assert causes["each#1[2]/out#1"] == ends["each#1[1]/out#1"]
    assert causes["each#1"] == ends["each#1[2]/out#1"]


def test_a_set_step_in_an_item_sees_the_state_of_the_item_before_i_set_3() -> None:
    state: JsonObject = {
        "type": "object",
        "properties": {"n": {"type": "integer"}},
        "required": ["n"],
    }
    body: JsonObject = {
        "note": {"kind": "set", "assign": {"n": "${ state.n + item + 1 }"}, "next": "out"},
        "out": {"kind": "end", "output": "${ state.n }"},
    }
    run = mapping(3, body, members={"state": state, "initialState": {"n": 0}}, concurrency=1)
    assert run.start()[-1] == command("complete-run", output=[1, 3, 6])


def test_a_step_entered_again_runs_its_items_again_i_map_3() -> None:
    each: JsonObject = {
        "kind": "map",
        "items": "${ input.list }",
        "concurrency": "unbounded",
        "body": graph(AT_ONCE),
        "next": "again",
    }
    again: JsonObject = {"kind": "skill", "uses": "weigh@^1", "next": "each"}
    analysis = process({"each": each, "again": again}, input_type=LIST)
    run = Run(analysis, skill("weigh"), pins=[pin("weigh")], data={"list": [0, 1]})
    run.start()
    found = run.send("step.completed", activation="again#1", attempt=1, output={})
    assert brief(found)[2:] == [
        "schedule-step each#2[0]/out#1",
        "complete-step each#2[0]/out#1",
        "schedule-step each#2[1]/out#1",
        "complete-step each#2[1]/out#1",
        "join-map each#2",
        "complete-step each#2",
        "schedule-step again#2",
    ]


# --- failure -------------------------------------------------------------------------------------


def failed(run: Run, index: int) -> list[JsonObject]:
    activation = f"each#1[{index}]/weigh#1"
    return run.send("step.failed", activation=activation, attempt=1, error=ERROR)


def cancelling(index: int, reason: str) -> JsonObject:
    return command("cancel-step", activation=f"each#1[{index}]/weigh#1", reason=reason)


def test_an_item_that_fails_cancels_the_others_and_fails_the_step_i_map_4_i_map_7() -> None:
    weigh: JsonObject = {**WEIGH, "timeout": "9s"}
    run = mapping(6, {**WEIGHED, "weigh": weigh}, concurrency=3, timeout="1m")
    run.start()
    weighed(run, 1, 11)
    # The items 0, 2 and 3 run, and 4 and 5 are never started.
    assert failed(run, 2) == [
        command("cancel-timer", timer="each#1[2]/weigh#1/timeout"),
        command("cancel-timer", timer="each#1[0]/weigh#1/timeout"),
        cancelling(0, "join"),
        command("cancel-timer", timer="each#1[3]/weigh#1/timeout"),
        cancelling(3, "join"),
        joining(1, 1, 4),
        command("fail-step", activation="each#1", attempt=1, error=ERROR),
        command("cancel-timer", timer="each#1/timeout"),
        command("fail-run", error=ERROR),
    ]
    assert weighed(run, 0, 10) == []


def test_the_failure_of_the_step_follows_on_error_i_map_8() -> None:
    run = mapping(2, onError="caught")
    run.start()
    found = failed(run, 0)
    assert found[1:3] == [
        joining(0, 1, 1),
        command("fail-step", activation="each#1", attempt=1, error=ERROR),
    ]
    assert found[-1] == command("complete-run", output="unavailable")


def test_a_failure_that_the_body_handles_does_not_fail_the_item_i_map_4() -> None:
    rest: JsonObject = {"kind": "end", "output": -1}
    body: JsonObject = {**WEIGHED, "weigh": {**WEIGH, "onError": "rest"}, "rest": rest}
    run = mapping(2, body)
    run.start()
    weighed(run, 1, 11)
    assert failed(run, 0)[-1] == command("complete-run", output=[-1, 11])


def test_items_that_fail_in_one_reaction_fail_the_step_once_i_map_4_i_map_7() -> None:
    """The end of the item 1 is still in the queue, and 2 was never started."""
    error: JsonObject = {"type": "lab/spilt", "payload": 0}
    found = mapping(3, {"out": FAIL}, concurrency=2).start()
    assert found[2:] == [
        command("schedule-step", activation="each#1[0]/out#1", attempt=1, kind="end"),
        command("fail-step", activation="each#1[0]/out#1", attempt=1, error=error),
        command("schedule-step", activation="each#1[1]/out#1", attempt=1, kind="end"),
        command(
            "fail-step", activation="each#1[1]/out#1", attempt=1, error={**error, "payload": 1}
        ),
        joining(0, 1, 2),
        command("fail-step", activation="each#1", attempt=1, error=error),
        command("fail-run", error=error),
    ]


def test_an_item_started_by_the_end_of_another_is_cancelled_by_a_failure_i_map_4() -> None:
    """The item 0 ends and starts 2 before the failure of the item 1 is reacted to."""
    body: JsonObject = {
        "pick": {
            "kind": "branch",
            "cases": [
                {"when": "${ item == 0 }", "next": "out"},
                {"when": "${ item == 1 }", "next": "rest"},
            ],
            "default": "weigh",
        },
        "rest": {
            "kind": "branch",
            "cases": [{"when": "${ item == 1 }", "next": "spill"}],
            "default": "out",
        },
        "spill": FAIL,
        "weigh": WEIGH,
        "out": {"kind": "end", "output": 0},
    }
    found = mapping(4, body, concurrency=2).start()
    failure = brief(found).index("fail-step each#1[1]/spill#1")
    assert brief(found)[failure + 1 :] == [
        "schedule-step each#1[2]/weigh#1",
        "cancel-step each#1[2]/weigh#1",
        "join-map each#1",
        "fail-step each#1",
        "fail-run",
    ]
    assert cancelling(2, "join") in found
    assert joining(1, 1, 2) in found


# --- timeout and cancellation --------------------------------------------------------------------


def test_a_timeout_cancels_the_items_that_run_i_map_6_i_map_7() -> None:
    run = mapping(5, concurrency=3, timeout="1m", onError="caught")
    run.start()
    weighed(run, 0, 10)
    found = run.send("timer.fired", timer="each#1/timeout")
    assert found[:5] == [
        cancelling(1, "timeout"),
        cancelling(2, "timeout"),
        cancelling(3, "timeout"),
        joining(1, 0, 4),
        command("fail-step", activation="each#1", attempt=1, error=TIMEOUT),
    ]
    assert found[-1] == command("complete-run", output="timeout")


def test_cancelling_the_run_cancels_the_items_first_and_joins_nothing_i_cancel_1() -> None:
    run = mapping(3, concurrency=2, timeout="1m")
    run.start()
    weighed(run, 0, 10)
    assert run.send("run.cancel-requested") == [
        cancelling(1, "run-cancelled"),
        cancelling(2, "run-cancelled"),
        command("cancel-timer", timer="each#1/timeout"),
        command("cancel-step", activation="each#1", reason="run-cancelled"),
        command("cancel-run"),
    ]


# --- nested maps ---------------------------------------------------------------------------------


def nested(inner_body: JsonObject, concurrency: JsonValue, policy: JsonObject | None = None) -> Run:
    """Return a run of a map over two items, each of which maps over the two integers below 2."""
    inner: JsonObject = {
        "kind": "map",
        "items": "${ input.list }",
        "as": "cell",
        "concurrency": concurrency,
        "body": graph(inner_body),
        "next": "out",
    }
    out: JsonObject = {"kind": "end", "output": "${ steps.inner.output }"}
    return mapping(2, {"inner": inner, "out": out}, concurrency=1, policy=policy)


def test_the_end_of_an_inner_map_starts_the_next_outer_item_i_map_3() -> None:
    """Every item is started in the reaction to the end of one before it."""
    run = nested({"last": {"kind": "end", "output": "${ item * 10 + cell }"}}, 1)
    found = run.start()
    assert [each["activation"] for each in found if each["type"] == "complete-step"] == [
        "each#1[0]/inner#1[0]/last#1",
        "each#1[0]/inner#1[1]/last#1",
        "each#1[0]/inner#1",
        "each#1[0]/out#1",
        "each#1[1]/inner#1[0]/last#1",
        "each#1[1]/inner#1[1]/last#1",
        "each#1[1]/inner#1",
        "each#1[1]/out#1",
        "each#1",
        "done#1",
    ]
    assert [each for each in found if each["type"] == "join-map"] == [
        joining(2, 0, 0, "each#1[0]/inner#1"),
        joining(2, 0, 0, "each#1[1]/inner#1"),
        joining(2, 0, 0),
    ]
    assert found[-1] == command("complete-run", output=[[0, 1], [10, 11]])


def test_a_failure_in_an_inner_map_fails_each_map_around_it_i_map_4() -> None:
    run = nested({**WEIGHED, "weigh": {**WEIGH, "with": {"n": "${ cell }"}}}, "unbounded")
    run.start()
    inner = "each#1[0]/inner#1"
    found = run.send("step.failed", activation=f"{inner}[1]/weigh#1", attempt=1, error=ERROR)
    assert found == [
        command("cancel-step", activation=f"{inner}[0]/weigh#1", reason="join"),
        joining(0, 1, 1, inner),
        command("fail-step", activation=inner, attempt=1, error=ERROR),
        joining(0, 1, 1),
        command("fail-step", activation="each#1", attempt=1, error=ERROR),
        command("fail-run", error=ERROR),
    ]


def test_a_timeout_cancels_an_inner_map_with_its_items_i_map_6() -> None:
    """A map that is cancelled is not joined."""
    run = nested(
        {**WEIGHED, "weigh": {**WEIGH, "with": {"n": "${ cell }"}}}, "unbounded", {"timeout": "1m"}
    )
    run.start()
    inner = "each#1[0]/inner#1"
    assert run.send("timer.fired", timer="each#1/timeout") == [
        command("cancel-step", activation=f"{inner}[0]/weigh#1", reason="timeout"),
        command("cancel-step", activation=f"{inner}[1]/weigh#1", reason="timeout"),
        command("cancel-step", activation=inner, reason="timeout"),
        joining(0, 0, 2),
        command("fail-step", activation="each#1", attempt=1, error=TIMEOUT),
        command("fail-run", error=TIMEOUT),
    ]
