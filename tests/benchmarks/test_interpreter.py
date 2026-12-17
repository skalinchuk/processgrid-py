"""Benchmarks of the interpreter, gated by ``scripts/verify.sh benchmark`` like the others.

A decision folds the whole history, so its cost has two parts: what every decision costs, which the
short history shows, and what each event of the history adds, which the long one shows. The runs of
a large ``map`` show the work for each item: all of them entered and ended in one decision, all of
them cancelled in one, and a whole run in which the items are answered one by one. That run folds
its history again for every answer, so its cost grows with the square of its items.

A decision on a large history takes longer than a round of the other benchmarks, so it is measured
over fewer rounds; the gate takes the fastest round all the same.
"""

from tests.benchmarks.test_benchmarks import ROUNDS, WARMUP_ROUNDS, Benchmark
from tests.unit.interpreter.runs import PACKAGE, SCHEMAS, TIME, graph, pin, process, skill, started

from processgrid.core._json import JsonObject
from processgrid.core.interpreter import (
    Command,
    Event,
    Manifests,
    PinnedManifest,
    Unbuilt,
    decide,
    read_history,
)
from processgrid.core.interpreter.commands import recorded
from processgrid.core.interpreter.events import read_event

FEWER_ROUNDS = 20
FEWER_WARMUP_ROUNDS = 2
VISITS = 500
"""How often the loop has gone round in the long history."""
ITEMS = 500
"""The items of the map that one decision goes through."""
ANSWERED = 50
"""The items of the map of a whole run, which has one decision for each."""

NUMBER: JsonObject = {"type": "integer"}
INPUT: JsonObject = {
    "type": "object",
    "properties": {"list": {"type": "array", "items": NUMBER}, "x": NUMBER},
    "required": ["list", "x"],
    "additionalProperties": False,
}
END: JsonObject = {"kind": "end", "output": "${ input.x }"}


class Played:
    """A run that a benchmark drives: typed events, with no check against a schema."""

    def __init__(self, steps: JsonObject, items: int) -> None:
        analysis = process(steps, input_type=INPUT)
        pinned = [PinnedManifest(PACKAGE, each) for each in (analysis, skill("weigh"))]
        self.manifests = Manifests(pinned, SCHEMAS)
        data: JsonObject = {"list": [*range(items)], "x": 1}
        self.history: list[Event] = list(read_history([started([pin("weigh")], data)]))

    def decide(self) -> tuple[Command, ...]:
        commands = decide(self.manifests, self.history)
        assert not isinstance(commands, Unbuilt)
        return commands

    def react(self) -> tuple[Command, ...]:
        """Decide, and append what the commands record."""
        commands = self.decide()
        first = len(self.history) + 1
        self.history += [recorded(each, first + index) for index, each in enumerate(commands)]
        return commands

    def record(self, kind: str, **members: str | int | JsonObject) -> None:
        sequence = len(self.history) + 1
        self.history.append(
            read_event({"type": kind, "sequence": sequence, "time": TIME, **members})
        )

    def answer(self, activation: str) -> None:
        self.record("step.completed", activation=activation, attempt=1, output={})


def weigh(following: str) -> JsonObject:
    return {"kind": "skill", "uses": "weigh@^1", "with": {"v": "${ input.x }"}, "next": following}


def over_the_list(body: JsonObject, items: int) -> Played:
    """Return a run of a map over ``items`` numbers, all of which run at once."""
    each: JsonObject = {
        "kind": "map",
        "items": "${ input.list }",
        "concurrency": "unbounded",
        "body": graph(body),
        "next": "done",
    }
    return Played({"each": each, "done": END}, items)


def looping(visits: int) -> Played:
    """Return a run that went round a loop of a skill and a branch ``visits`` times."""
    again: JsonObject = {"when": "${ input.x > 0 }", "next": "weigh"}
    branch: JsonObject = {"kind": "branch", "cases": [again], "default": "done"}
    run = Played({"weigh": weigh("again"), "again": branch, "done": END}, 0)
    run.react()
    for visit in range(1, visits + 1):
        run.answer(f"weigh#{visit}")
        if visit < visits:
            run.react()
    return run


def test_decision_on_a_short_history(benchmark: Benchmark) -> None:
    run = looping(1)
    commands = benchmark.pedantic(run.decide, rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS)
    assert len(commands) == 3


def test_decision_on_a_long_history(benchmark: Benchmark) -> None:
    run = looping(VISITS)
    # A round is an answer, the step and the branch after it, and the next entry.
    assert len(run.history) == 4 * VISITS - 1
    commands = benchmark.pedantic(
        run.decide, rounds=FEWER_ROUNDS, warmup_rounds=FEWER_WARMUP_ROUNDS
    )
    assert len(commands) == 3


def test_decision_that_runs_a_large_map(benchmark: Benchmark) -> None:
    run = over_the_list({"end": END}, ITEMS)
    commands = benchmark.pedantic(
        run.decide, rounds=FEWER_ROUNDS, warmup_rounds=FEWER_WARMUP_ROUNDS
    )
    assert commands[-1].type == "complete-run"
    assert len(commands) > 2 * ITEMS


def test_decision_that_cancels_a_large_map(benchmark: Benchmark) -> None:
    run = over_the_list({"weigh": weigh("end"), "end": END}, ITEMS)
    run.react()
    run.record("run.cancel-requested")
    commands = benchmark.pedantic(
        run.decide, rounds=FEWER_ROUNDS, warmup_rounds=FEWER_WARMUP_ROUNDS
    )
    assert len(commands) == ITEMS + 2


def test_run_of_a_map_whose_items_are_answered_one_by_one(benchmark: Benchmark) -> None:
    def whole() -> str:
        run = over_the_list({"weigh": weigh("end"), "end": END}, ANSWERED)
        run.react()
        for index in range(ANSWERED):
            run.answer(f"each#1[{index}]/weigh#1")
            run.react()
        return run.history[-1].type

    last = benchmark.pedantic(whole, rounds=FEWER_ROUNDS, warmup_rounds=FEWER_WARMUP_ROUNDS)
    assert last == "run.completed"
