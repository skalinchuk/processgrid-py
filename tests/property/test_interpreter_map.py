"""A map step runs at most as many items as it may, whatever the order in which they end."""

from hypothesis import given
from hypothesis import strategies as st
from tests.unit.interpreter.runs import Run, command, graph, pin, process, skill

from processgrid.core._json import JsonObject, JsonValue


def _entered(commands: list[JsonObject]) -> set[int]:
    """Return the indexes of the items whose first step ``commands`` schedule."""
    return set(_inputs(commands))


def _inputs(commands: list[JsonObject]) -> dict[int, JsonValue]:
    """Return the input of the first step of every item that ``commands`` start."""
    return {
        int(str(each["activation"]).split("[")[1].split("]")[0]): each["input"]
        for each in commands
        if each["type"] == "schedule-step" and each["kind"] == "skill"
    }


@given(
    items=st.lists(st.integers(-(10**6), 10**6), min_size=1, max_size=6),
    concurrency=st.integers(1, 7) | st.just("unbounded"),
    failing=st.none() | st.integers(0, 5),
    data=st.data(),
)
def test_the_items_run_within_the_concurrency_and_join_in_the_order_of_the_list(
    items: list[int], concurrency: int | str, failing: int | None, data: st.DataObject
) -> None:
    """Whatever the items hold, each is given to the body, and what that returns is joined."""
    count = len(items)
    body: JsonObject = {
        "weigh": {
            "kind": "skill",
            "uses": "weigh@^1",
            "with": {"item": "${ item }"},
            "next": "out",
        },
        "out": {"kind": "end", "output": "${ steps.weigh.output }"},
    }
    each: JsonObject = {
        "kind": "map",
        "items": "${ input.list }",
        "concurrency": concurrency,
        "body": graph(body),
        "next": "done",
    }
    steps: JsonObject = {"each": each, "done": {"kind": "end", "output": "${ steps.each.output }"}}
    numbers: JsonObject = {"type": "array", "items": {"type": "integer"}}
    input_type: JsonObject = {
        "type": "object",
        "properties": {"list": numbers},
        "required": ["list"],
    }
    run = Run(
        process(steps, input_type=input_type),
        skill("weigh", output_type={"type": "integer"}),
        pins=[pin("weigh")],
        data={"list": list[JsonValue](items)},
    )
    most = concurrency if isinstance(concurrency, int) else count
    commands = run.start()
    running, started, completed = _entered(commands), min(count, most), 0
    given_to, outputs = _inputs(commands), dict[int, int]()
    while running:
        assert running <= set(range(started))
        assert len(running) == min(most, count - completed)
        index = data.draw(st.sampled_from(sorted(running)), label="the item that ends")
        step: JsonObject = {"activation": f"each#1[{index}]/weigh#1", "attempt": 1}
        if index == failing:
            commands = run.send("step.failed", **step, error={"type": "unavailable"})
            cancelled = [each for each in commands if each["type"] == "cancel-step"]
            assert len(cancelled) == len(running) - 1
            join = {"completed": completed, "failed": 1, "cancelled": count - completed - 1}
            assert command("join-map", activation="each#1", **join) in commands
            assert commands[-1]["type"] == "fail-run"
            return
        outputs[index] = data.draw(st.integers(-(10**6), 10**6), label="what it returns")
        commands = run.send("step.completed", **step, output=outputs[index])
        given_to |= _inputs(commands)
        entered = _entered(commands)
        # The next item is the one of the lowest index that was not started.
        assert entered == ({started} if started < count else set())
        started, completed = started + len(entered), completed + 1
        running = running - {index} | entered
    assert given_to == {index: {"item": item} for index, item in enumerate(items)}
    joined: list[JsonValue] = [outputs[index] for index in range(count)]
    assert commands[-1] == command("complete-run", output=joined)
