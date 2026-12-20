"""Agents and processes that are called as skills, and what becomes of the runs they get."""

import asyncio
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path

import pytest
from tests.unit.runtime.bench import (
    TEXT,
    Bench,
    Journal,
    Package,
    call,
    code_skill,
    done,
    manifest,
    of,
    prepare,
    process,
    quiet,
    types,
    until,
    within,
)
from tests.unit.runtime.test_agents import Answers, agent_package
from tests.unit.runtime.test_child_runs import parent
from tests.unit.runtime.test_executor import Works, forever, weighed

from processgrid.core._json import JsonObject, JsonValue
from processgrid.ports import SkillRequest
from processgrid.runtime.called import called_run
from processgrid.runtime.executor import EngineError
from processgrid.runtime.jsondata import write_json

ANYTHING: list[JsonValue] = [{}, {"description": "Whatever it finds."}]


def calling(
    *, named: str = "judge", input_type: JsonValue = None, output: JsonValue = None
) -> Package:
    """Return a package whose process calls an agent in a skill step."""
    package = agent_package()
    agent = package.manifests[0]
    assert isinstance(agent["spec"], dict)
    agent["metadata"] = {"name": named, "version": "1.0.0"}
    given = agent["spec"]["input"] if input_type is None else input_type
    agent["spec"] |= {"input": given, "output": TEXT if output is None else output}
    ended: JsonObject = {"kind": "end", "output": "ended"}
    steps: JsonObject = {"work": call(named), "done": ended if output is not None else done("work")}
    if input_type is not None:
        steps["work"] = {**call(named), "with": "V-1"}
    package.manifests[3] = process(steps)
    return package


@pytest.mark.parametrize(
    ("named", "taken", "expected"),
    [
        ("called-agent", [], "called-agent"),
        ("judge", ["called-agent"], "called-agent-2"),
        ("judge", ["called-agent", "called-agent-2"], "called-agent-3"),
    ],
)
def test_the_process_of_a_called_agent_takes_no_name_of_the_package(
    named: str, taken: list[str], expected: str, tmp_path: Path
) -> None:
    """An agent of the name that it has is still there, and so is a process."""
    package = calling(named=named)
    other: JsonObject = {"done": {"kind": "end", "output": "x"}}
    package.manifests += [process(other, name=name) for name in taken]
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        bench = Bench(models=Answers(["fine"]))
        assert (await bench.final(await bench.start(deployment)))["output"] == "fine"
        started = (await bench.history(called_run("r1/work#1", 1)))[0]["process"]
        assert isinstance(started, dict)
        assert started["name"] == expected

    asyncio.run(main())


@pytest.mark.parametrize("output", ANYTHING)
@pytest.mark.parametrize("answer", ["a", 7])
def test_an_agent_whose_output_has_no_type_for_expressions(
    output: JsonValue, answer: JsonValue, tmp_path: Path
) -> None:
    deployment = prepare(calling(output=output), tmp_path)

    async def main() -> None:
        bench = Bench(models=Answers([answer]))
        assert (await bench.final(await bench.start(deployment)))["output"] == "ended"
        assert of(await bench.history(), "step.completed")[0]["output"] == answer
        assert types(await bench.history(called_run("r1/work#1", 1)))[-1] == "run.completed"

    asyncio.run(main())


@pytest.mark.parametrize(
    "given", ["V-1", 5, Decimal("1.5"), True, None, [1, "a", {}], {"a": 1, "b": [None]}, {}, []]
)
def test_an_agent_whose_input_has_no_type_for_expressions(given: JsonValue, tmp_path: Path) -> None:
    """Whatever the input is, the model gets it as it is."""
    package = calling(input_type={})
    steps: JsonObject = {"work": {**call("judge"), "with": given}, "done": done("work")}
    package.manifests[3] = process(steps)
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        models = Answers(["fine"])
        bench = Bench(models=models)
        assert (await bench.final(await bench.start(deployment)))["output"] == "fine"
        assert models.requests[0].input == given
        await bench.history(called_run("r1/work#1", 1))

    asyncio.run(main())


# --- Calls that are given up ---------------------------------------------------------------------


def nesting(**members: JsonValue) -> Package:
    """Return a package whose process calls the process ``inner`` in a skill step."""
    inner: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    steps: JsonObject = {"work": call("inner", **members), "done": done("work")}
    return Package([code_skill("weigh"), process(steps), process(inner, name="inner")])


NESTED = called_run("r1/work#1", 1)


class Held(Journal):
    """A store that holds back what is done with the run of the call, until it is let go."""

    def __init__(self, what: str) -> None:
        super().__init__()
        self._what = what
        self.reached, self.go = asyncio.Event(), asyncio.Event()

    async def _hold(self, what: str, run: str) -> None:
        if (what, run) == (self._what, NESTED):
            self.reached.set()
            await self.go.wait()

    async def read(self, run: str) -> tuple[JsonObject, ...]:
        await self._hold("read", run)
        return await super().read(run)

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        if events[0]["type"] == "run.started":
            await self._hold("create", run)
        await super().append(run, events)


@pytest.mark.parametrize("what", ["read", "create"])
def test_a_call_that_is_given_up_before_its_run_is_there(what: str, tmp_path: Path) -> None:
    """Nothing of it executes, whenever the store answers."""
    deployment = prepare(nesting(timeout="1s"), tmp_path)

    async def main() -> None:
        store, works = Held(what), Works(weighed)
        bench = Bench(store=store, executors=[works])
        run = await bench.start(deployment)
        await store.reached.wait()
        # What is being created is found among what the run started.
        assert [each.id for each in run.started] == ([NESTED] if what == "create" else [])
        await bench.advance(seconds=2)
        assert (await bench.final(run))["error"] == {"type": "timeout"}
        store.go.set()
        await quiet()
        assert works.requests == []
        nested = types(await bench.history(NESTED))
        if what == "read":
            assert nested == []
        else:
            assert nested[0] == "run.started"
            assert nested.count("run.cancel-requested") == 1
            assert nested[-1] == "run.cancelled"

    asyncio.run(main())


def test_a_call_that_is_given_up_while_its_run_is_taken_up(tmp_path: Path) -> None:
    """After a restart the store has the run, and it is cancelled there."""
    deployment = prepare(nesting(timeout="1s"), tmp_path)

    async def main() -> None:
        store = Held("read")
        store.go.set()
        first, works = Bench(store=store, executors=[Works(forever)]), Works(weighed)
        await first.start(deployment)
        await quiet()
        await first.executor.close()
        store.go.clear()
        second = Bench(store=store, executors=[works])
        await second.executor.resume(deployment, "r1")
        await quiet()
        await second.advance(seconds=2)
        assert (await second.final(second.executor.run("r1")))["error"] == {"type": "timeout"}
        store.go.set()
        await until(lambda: NESTED in {name for name, _ in second.telemetry.events})
        await quiet()
        assert types(await second.history(NESTED))[-1] == "run.cancelled"

    asyncio.run(main())


def test_a_run_that_is_not_created_is_not_among_those_started(tmp_path: Path) -> None:
    deployment = prepare(nesting(), tmp_path)

    class Full(Journal):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run == NESTED:
                raise OSError("no space is left")
            await super().append(run, events)

    async def main() -> None:
        bench = Bench(store=Full())
        run = await bench.start(deployment)
        error = (await bench.final(run))["error"]
        assert error == {"type": "execution-failed", "message": "OSError: no space is left"}
        assert run.started == []

    asyncio.run(main())


def test_closing_the_engine_gives_no_call_up(tmp_path: Path) -> None:
    """The run of the call stays where it is, and goes on after a restart (``C-APPLY-8``)."""
    deployment = prepare(nesting(), tmp_path)

    async def main() -> None:
        store, before = Journal(), Works(forever)
        first = Bench(store=store, executors=[before])
        await first.start(deployment)
        await until(lambda: bool(before.requests))
        await first.executor.close()
        assert "run.cancel-requested" not in types(store.grown(NESTED))
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"
        assert len(of(await second.history(NESTED), "run.started")) == 1

    asyncio.run(main())


# --- The payloads of a run that another needs ----------------------------------------------------


class Stops(Journal):
    """A store that takes no event of the type ``at`` in ``r1``, as if the engine stopped there."""

    def __init__(self, at: str) -> None:
        super().__init__()
        self.at = at

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        if run == "r1" and events[0]["type"] == self.at:
            await asyncio.Event().wait()
        await super().append(run, events)


def reducing(package: Package, mode: str = "digest") -> Package:
    """Return ``package`` with an environment that keeps no payload in full."""
    modes: JsonObject = {"payloadCapture": {"inputs": mode, "outputs": mode}}
    package.manifests.append(manifest("Environment", "bench", modes, None))
    return package


CHILDREN = pytest.mark.parametrize(
    ("package", "child", "recorded"),
    [(parent, "r1~1", "subprocess.completed"), (nesting, NESTED, "step.completed")],
    ids=["child", "call"],
)


@CHILDREN
def test_a_result_outlives_a_restart_until_it_is_recorded(
    package: Callable[[], Package], child: str, recorded: str, tmp_path: Path
) -> None:
    """E-RED-2, C-APPLY-10: the child is reduced at its end, and its result is kept beside it."""
    deployment = prepare(reducing(package()), tmp_path)

    async def main() -> None:
        store = Stops(recorded)
        first = Bench(store=store, executors=[Works(weighed)])
        await first.start(deployment)
        await until(lambda: store.reduced == [child])
        await quiet()
        # While the parent cannot record the result, nothing else of the child is there in full.
        kept = await first.history(child)
        assert "V-1" not in write_json([*kept])
        assert "weigh 1" not in write_json([*kept])
        assert kept == await first.executor.history(first.executor.run(child))
        result = await store.result(child)
        assert result is not None
        assert (result["type"], result["output"]) == ("run.completed", "weigh 1")
        await first.executor.close()

        store.at, works = "", Works(weighed)
        second = Bench(store=store, executors=[works])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"
        assert works.requests == []
        assert store.reduced == [child, "r1"]
        results = [each for each in of(store.grown("r1"), recorded) if "cause" not in each]
        assert len(results) == 1
        await until(lambda: child not in store.results)
        for name in (child, "r1"):
            history = await second.history(name)
            assert history[0]["redacted"]
            assert history == await second.executor.history(second.executor.run(name))

    asyncio.run(main())


@CHILDREN
def test_a_result_that_was_reduced_too_early_is_never_null(
    package: Callable[[], Package], child: str, recorded: str, tmp_path: Path
) -> None:
    """The run stops with the reason; a retry or a handler would hide it."""
    deployment = prepare(reducing(package()), tmp_path)

    async def main() -> None:
        store = Stops(recorded)
        first = Bench(store=store, executors=[Works(weighed)])
        await first.start(deployment)
        await until(lambda: store.reduced == [child])
        await first.executor.close()
        kept = list(await store.read(child))
        kept[-1] = {**kept[-1], "output": None, "redacted": {"/output": {"capture": "none"}}}
        await store.reduce(child, kept)

        store.at = ""
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        run = second.executor.run("r1")
        with pytest.raises(EngineError, match=f"the result of the run {child} was reduced"):
            await within(second.executor.outcome(run))
        assert recorded not in types(await store.read("r1"))

    asyncio.run(main())


@CHILDREN
def test_what_a_stopped_engine_left_in_full_is_reduced(
    package: Callable[[], Package], child: str, recorded: str, tmp_path: Path
) -> None:
    """E-RED-2, when the engine stopped after the parent had ended and before it reduced either."""
    deployment = prepare(reducing(package()), tmp_path)

    async def main() -> None:
        before = Journal()
        first = Bench(store=before, executors=[Works(weighed)])
        await first.final(await first.start(deployment))
        await first.executor.close()
        store = Journal()
        for name in (child, "r1"):
            await store.append(name, before.grown(name))
        assert recorded in types(await store.read("r1"))
        second = Bench(store=store)
        await second.executor.resume(deployment, "r1")
        await until(lambda: len(store.reduced) > 1)
        for name in (child, "r1"):
            assert await store.read(name) == await before.read(name)
        # Once is enough.
        third = Bench(store=store)
        await third.executor.resume(deployment, "r1")
        await quiet()
        assert sorted(store.reduced) == sorted([child, "r1"])

    asyncio.run(main())


def test_a_detached_child_is_reduced_at_its_end(tmp_path: Path) -> None:
    """Nobody waits for its result."""
    deployment = prepare(reducing(parent(mode="detached")), tmp_path)

    async def main() -> None:
        store = Journal()
        bench = Bench(store=store, executors=[Works(weighed)])
        await bench.final(await bench.start(deployment))
        await until(lambda: len(store.reduced) > 1)
        assert sorted(store.reduced) == ["r1", "r1~1"]

    asyncio.run(main())


def test_a_call_is_reduced_when_its_step_was_given_up(tmp_path: Path) -> None:
    """An element that ended is of no use once the composite that called it timed out."""
    elements: list[JsonValue] = [
        {"id": "one", "uses": "inner@^1", "with": "${ input }"},
        {"id": "two", "uses": "shake@^1", "with": "${ input }"},
    ]
    both = code_skill("both")
    assert isinstance(both["spec"], dict)
    both["spec"]["implementation"] = {
        "kind": "composite",
        "steps": elements,
        "result": "${ steps.one.output }",
    }
    package = nesting()
    waiting: JsonObject = {
        "work": call("both", after="rest", timeout="1s", onError="rest"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": {"kind": "end", "output": "x"},
    }
    package.manifests[1] = process(waiting)
    package.manifests += [both, code_skill("shake")]
    deployment = prepare(reducing(package), tmp_path)

    async def main() -> None:
        async def slow(request: SkillRequest) -> JsonValue:
            return await (forever if request.name == "shake" else weighed)(request)

        class Others(Works):
            def runs(self, package: str, name: str) -> bool:
                return bool(package) and name != "both"

        store, works = Journal(), Others(slow)
        bench = Bench(store=store, executors=[works])
        run = await bench.start(deployment)
        await until(lambda: len(works.requests) > 1)
        ended = called_run("r1/work#1/one", 1)
        assert store.reduced == [ended]
        assert store.results == {ended}
        await bench.advance(seconds=2)
        assert run.final is None
        assert store.results == set()

    asyncio.run(main())


def test_a_history_that_cannot_be_reduced_is_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The parent has the result and goes on; what is left is said."""
    deployment = prepare(reducing(nesting()), tmp_path)

    class Stuck(Journal):
        async def reduce(
            self, run: str, events: Sequence[JsonObject], result: JsonObject | None = None
        ) -> None:
            if run == NESTED:
                raise OSError("read only")
            await super().reduce(run, events, result)

        async def forget(self, run: str) -> None:
            raise OSError(f"{run} is read only")

    async def main() -> None:
        bench = Bench(store=Stuck(), executors=[Works(weighed)])
        assert (await bench.final(await bench.start(deployment)))["output"] == "weigh 1"
        assert f"the history of {NESTED} is not reduced: OSError" in caplog.text
        assert f"the result of {NESTED} is still kept: OSError" in caplog.text

    asyncio.run(main())


@CHILDREN
def test_a_result_is_kept_when_the_engine_stopped_before_it_reduced_the_child(
    package: Callable[[], Package], child: str, recorded: str, tmp_path: Path
) -> None:
    """The child is in full then; it is reduced when it is taken up, and its result delivered."""
    deployment = prepare(reducing(package()), tmp_path)

    async def main() -> None:
        before = Journal()
        first = Bench(store=before, executors=[Works(weighed)])
        await first.final(await first.start(deployment))
        await first.executor.close()
        store = Journal()
        await store.append(child, before.grown(child))
        parents = before.grown("r1")
        await store.append("r1", parents[: types(parents).index(recorded)])
        second = Bench(store=store, executors=[Works(forever)])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"
        await until(lambda: sorted(store.reduced) == sorted([child, "r1"]))
        assert store.results == set()

    asyncio.run(main())
